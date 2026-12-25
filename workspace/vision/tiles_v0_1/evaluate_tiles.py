"""Leakage-safe offline accuracy reporting for Tiles V0.1."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from .labels import approved_labels
from .taxonomy import category_for
from .template_classifier import (Classification, TemplateTileClassifier,
                                  _canonical_region, _feature, _normalize_tile_face)


def _group_key(label):
    """Return the coarsest available independent source group.

    source_session should identify one recording/session (for example one video).
    Holding out only source_frame can leak adjacent frames from the same recording
    into both template training and evaluation, so source_session takes priority.
    """
    return str(
        label.get("source_session")
        or label.get("source_frame")
        or label["image"]
    )


def _crop_label(root, label):
    image_path = root / label["image"]
    if not image_path.exists():
        raise FileNotFoundError(image_path)
    with Image.open(image_path) as source:
        x, y, width, height = label["bbox"]
        if x < 0 or y < 0 or width <= 0 or height <= 0:
            raise ValueError("label bbox must have positive dimensions")
        if Path(label["image"]).parts[:1] == ("templates",):
            return source.convert("RGB")
        if x + width > source.width or y + height > source.height:
            raise ValueError(f"label bbox exceeds image: {label['image']}")
        return source.convert("RGB").crop((x, y, x + width, y + height))


def summarize_predictions(rows, *, total_labels, confidence_threshold):
    scorable = len(rows)
    correct = sum(row["correct"] for row in rows)
    accepted = [row for row in rows if row["confidence"] >= confidence_threshold]
    accepted_correct = sum(row["correct"] for row in accepted)
    category_correct = sum(row["category_correct"] for row in rows)

    per_class = defaultdict(lambda: {
        "scorable": 0, "correct": 0, "accepted": 0, "accepted_correct": 0,
    })
    per_region = defaultdict(lambda: {"scorable": 0, "correct": 0})
    confusion = defaultdict(Counter)
    for row in rows:
        cls = per_class[row["true_tile"]]
        cls["scorable"] += 1
        cls["correct"] += int(row["correct"])
        if row["confidence"] >= confidence_threshold:
            cls["accepted"] += 1
            cls["accepted_correct"] += int(row["correct"])
        reg = per_region[row["region"]]
        reg["scorable"] += 1
        reg["correct"] += int(row["correct"])
        confusion[row["true_tile"]][row["predicted_tile"]] += 1

    for stats in per_class.values():
        stats["accuracy"] = (
            stats["correct"] / stats["scorable"] if stats["scorable"] else None
        )
        stats["accepted_accuracy"] = (
            stats["accepted_correct"] / stats["accepted"]
            if stats["accepted"] else None
        )
    for stats in per_region.values():
        stats["accuracy"] = (
            stats["correct"] / stats["scorable"] if stats["scorable"] else None
        )

    return {
        "total_approved_labels": total_labels,
        "scorable_labels": scorable,
        "unscorable_labels": total_labels - scorable,
        "scorable_coverage": scorable / total_labels if total_labels else 0.0,
        "exact_accuracy": correct / scorable if scorable else None,
        "category_accuracy": category_correct / scorable if scorable else None,
        "confidence_threshold": confidence_threshold,
        "accepted_labels": len(accepted),
        "accepted_fraction_of_scorable": (
            len(accepted) / scorable if scorable else 0.0
        ),
        "accepted_accuracy": (
            accepted_correct / len(accepted) if accepted else None
        ),
        "per_class": dict(sorted(per_class.items())),
        "per_region": dict(sorted(per_region.items())),
        "confusion": {
            truth: dict(sorted(pred.items()))
            for truth, pred in sorted(confusion.items())
        },
    }


class _OfflineClassifier(TemplateTileClassifier):
    """Opt-in alignment experiments isolated from runtime and gold scoring."""

    def classify(self, image, region=None, *, tolerate_shift=False, wide_rerank=False):
        if not (tolerate_shift or wide_rerank):
            return super().classify(image, region=region)
        region = _canonical_region(region)
        sample = _feature(image, region=region)
        templates = (
            self.regional_templates.get(region, {})
            if region is not None else self.templates
        )
        if not templates:
            raise ValueError(f"No approved templates are available for {region}")
        return self._match_feature(sample, templates, tolerate_shift, wide_rerank)

    @staticmethod
    def _match_feature(sample, templates, tolerate_shift, wide_rerank):
        local_radius = 2
        radius = 6 if wide_rerank else local_radius
        if tolerate_shift or wide_rerank:
            sample = cv2.copyMakeBorder(
                sample, radius, radius, radius, radius, cv2.BORDER_REPLICATE
            )

        def similarity(template):
            scores = cv2.matchTemplate(sample, template, cv2.TM_CCOEFF_NORMED)
            local = slice(radius - local_radius, radius + local_radius + 1)
            confidence = (float(scores[radius, radius]) + float(scores[local, local].max())) / 2
            # A wider alignment can resolve repeated strokes, but must not
            # increase the confidence used for acceptance.
            rank = (confidence + float(scores.max())) / 2 if wide_rerank else confidence
            return rank, confidence

        best_tile, best_rank, best_score = None, float("-inf"), 0.0
        for tile_id, examples in templates.items():
            rank, score = max(similarity(template) for template in examples)
            if not np.isfinite(rank):
                rank = score = -1.0
            if rank > best_rank:
                best_tile, best_rank, best_score = tile_id, rank, score
        return Classification(best_tile, max(0.0, best_score))


def _gray(crop):
    face = _normalize_tile_face(crop).convert("RGB").resize((48, 72))
    return cv2.cvtColor(np.asarray(face), cv2.COLOR_RGB2GRAY)


class GrayHandProbe:
    """Compare a fixed candidate to a full competing bank on held-out crops.

    The caller must group clips from the same match under one source ID.
    Draw templates can compete as in concealed_identity, but queries are hand only.
    """

    def __init__(self, examples, *, query_group):
        if not query_group:
            raise ValueError("A known query group is required")
        self._bank = defaultdict(list)
        for group, tile, crop in examples:
            if not group or group == query_group:
                raise ValueError("Missing or overlapping training source")
            self._bank[tile].append(_gray(crop))
        if len(self._bank) < 2:
            raise ValueError("Competing classes are required")

    def compare(self, crop, original):
        """Report evidence only. Original score, winner and rejection stay intact."""
        check = _OfflineClassifier._match_feature(
            _gray(crop), self._bank, tolerate_shift=True, wide_rerank=False,
        )
        return {
            "original_tile": original.tile_id,
            "original_score": original.confidence,
            "gray_tile": check.tile_id,
            "gray_score": check.confidence,
            "additional_agreement": (
                original.tile_id in {"S1", "M8"}
                and 0 <= original.confidence < 0.82
                and original.tile_id == check.tile_id
                and 0.82 <= check.confidence <= 1
            ),
            "development_only": True,
            "safe_for_runtime": False,
        }


def _smooth_confirmation(classifier, crop, prediction):
    """Offline hand-only diagnostic. Repeated bamboo strokes can alias under blur."""
    if prediction.tile_id in {f"S{i}" for i in range(1, 10)}:
        return None

    def smooth(feature):
        return cv2.GaussianBlur(feature, (3, 3), 0)

    # Keep all competitors, including bamboo, in the held-out comparison.
    templates = {
        tile: tuple(smooth(value) for value in values)
        for tile, values in classifier.regional_templates["hand_region"].items()
    }
    return classifier._match_feature(
        smooth(_feature(crop, region="hand_region")), templates,
        tolerate_shift=True, wide_rerank=True,
    )


def evaluate_template_dataset(dataset_root, *, confidence_threshold=0.80,
                              template_scope="all_regions", tolerate_shift=False,
                              wide_rerank=False, smooth_confirmation=False,
                              excluded_template_groups=(), gray_confirmation=False):
    """Leave one independent source group out and report exact tile accuracy.

    Labels should set source_session to the recording/session ID whenever several
    frames come from the same video. source_session is preferred over
    source_frame so adjacent frames cannot leak across train/test. A test label is
    scored only if its true tile class has at least one approved training example
    outside the held-out group. Missing cross-group class coverage is reported as
    unscorable instead of being hidden inside accuracy.
    """
    if isinstance(confidence_threshold, bool) or not isinstance(
            confidence_threshold, (int, float)):
        raise ValueError("confidence_threshold must be numeric")
    if not 0 <= confidence_threshold <= 1:
        raise ValueError("confidence_threshold must be between 0 and 1")

    if gray_confirmation and (template_scope != "same_region" or confidence_threshold != 0.82):
        raise ValueError("Gray confirmation requires same_region and threshold 0.82")
    if smooth_confirmation and (not wide_rerank or template_scope != "same_region"):
        raise ValueError("Smoothing requires same_region and wide_rerank")
    root = Path(dataset_root)
    labels = [row for row in approved_labels(root) if not row.get("gold_skin_only")]
    if not labels:
        raise ValueError("No approved labels; accuracy cannot be measured")

    groups = defaultdict(list)
    for label in labels:
        groups[_group_key(label)].append(label)
    if len(groups) < 2:
        raise ValueError(
            "Need approved labels from at least two independent source groups "
            "for leakage-safe holdout evaluation"
        )

    excluded = set(excluded_template_groups)
    unknown = excluded.difference(groups)
    if unknown:
        raise ValueError(f"Unknown template groups: {sorted(unknown)}")
    if len(groups) - len(excluded) < 2:
        raise ValueError("Need at least two remaining template groups")

    rows = []
    unscorable = []
    all_labels = tuple(labels)
    for group_key, test_labels in sorted(groups.items()):
        train_labels = tuple(
            label for label in all_labels
            if _group_key(label) != group_key and _group_key(label) not in excluded
        )
        if template_scope == "all_regions":
            region_batches = ((None, tuple(test_labels), train_labels),)
        else:
            region_batches = tuple(
                (
                    region,
                    tuple(
                        label for label in test_labels
                        if label["region"] == region
                    ),
                    tuple(
                        label for label in train_labels
                        if label["region"] == region
                    ),
                )
                for region in sorted({
                    label["region"] for label in test_labels
                })
            )

        for region, region_test_labels, region_train_labels in region_batches:
            train_classes = {
                label["tile_id"] for label in region_train_labels
            }
            eligible = [
                label for label in region_test_labels
                if label["tile_id"] in train_classes
            ]
            unscorable.extend(
                {
                    "group": group_key,
                    "image": label["image"],
                    "tile_id": label["tile_id"],
                    "region": label["region"],
                    "reason": (
                        "true_class_missing_outside_holdout_group"
                        if template_scope == "all_regions"
                        else
                        "true_class_missing_outside_holdout_group_in_region"
                    ),
                }
                for label in region_test_labels
                if label["tile_id"] not in train_classes
            )
            if not eligible:
                continue
            classifier = _OfflineClassifier.from_labels(
                root, region_train_labels
            )
            gray_probe = None
            if gray_confirmation and region == "hand_region" and any(
                    not r.get("source_session") for r in region_test_labels):
                raise ValueError("Missing hand query session")
            if gray_confirmation and region == "hand_region":
                if len(train_classes) >= 2:
                    gray_probe = GrayHandProbe(
                        ((r.get("source_session"), r["tile_id"], _crop_label(root, r))
                         for r in region_train_labels),
                        query_group=group_key,
                    )
            for label in eligible:
                crop = _crop_label(root, label)
                prediction = classifier.classify(
                    crop,
                    tolerate_shift=tolerate_shift,
                    wide_rerank=wide_rerank,
                    region=(
                        label["region"]
                        if template_scope == "same_region"
                        else None
                    ),
                )
                evidence = {}
                confidence = prediction.confidence
                if (smooth_confirmation and region == "hand_region"
                        and confidence < confidence_threshold):
                    check = _smooth_confirmation(classifier, crop, prediction)
                    if check is not None:
                        evidence = {
                            "original_confidence": confidence,
                            "smooth_tile": check.tile_id,
                            "smooth_confidence": check.confidence,
                        }
                        if (check.tile_id == prediction.tile_id
                                and check.confidence >= confidence_threshold):
                            confidence = check.confidence
                if gray_probe is not None and confidence < confidence_threshold:
                    paired = gray_probe.compare(crop, prediction)
                    evidence["gray_probe"] = paired
                    if paired["additional_agreement"]:
                        confidence = paired["gray_score"]
                true_tile = label["tile_id"]
                predicted_tile = prediction.tile_id
                rows.append({
                    "group": group_key,
                    "image": label["image"],
                    "region": label["region"],
                    "true_tile": true_tile,
                    "predicted_tile": predicted_tile,
                    "confidence": confidence,
                    **evidence,
                    "correct": predicted_tile == true_tile,
                    "true_category": category_for(true_tile),
                    "predicted_category": category_for(predicted_tile),
                    "category_correct": (
                        category_for(predicted_tile)
                        == category_for(true_tile)
                    ),
                })

    report = summarize_predictions(
        rows,
        total_labels=len(labels),
        confidence_threshold=float(confidence_threshold),
    )
    report.update({
        "method": (
            "leave_source_session_or_group_out"
            if template_scope == "all_regions"
            else "leave_source_session_or_group_out_same_region"
        ),
        "template_scope": template_scope,
        "distinct_source_groups": len(groups),
        "unscorable": unscorable,
        "predictions": rows,
        "safe_for_executor": False,
    })
    if gray_confirmation:
        report["gray_confirmation"] = True
    if excluded:
        # Keep every query, even those from excluded template sources.
        report["excluded_template_groups"] = sorted(excluded)
        report["excluded_template_labels"] = sum(len(groups[g]) for g in excluded)
    if tolerate_shift or wide_rerank:
        report.update(tolerate_shift=True, wide_rerank=wide_rerank)
    if smooth_confirmation:
        report["smooth_confirmation"] = True
    return report


def main():
    parser = argparse.ArgumentParser(
        description="Leakage-safe Tiles V0.1 offline accuracy report")
    parser.add_argument("--dataset", default="dataset/tiles_v0_1")
    parser.add_argument("--confidence", type=float, default=0.80)
    parser.add_argument(
        "--template-scope",
        choices=("all_regions", "same_region"),
        default="all_regions",
    )
    parser.add_argument(
        "--tolerate-shift", action="store_true",
        help="Average centered NCC with the best match within ±2 normalized pixels.",
    )
    parser.add_argument(
        "--wide-rerank", action="store_true",
        help="Include ±6 pixel peak NCC in ranking only; implies --tolerate-shift.",
    )
    parser.add_argument(
        "--smooth-confirmation", action="store_true",
        help="Offline non-bamboo hand experiment. Requires same_region and wide rerank.",
    )
    parser.add_argument(
        "--exclude-template-group", action="append", default=[],
        help="Exclude one training source only. Repeatable. Queries stay in the report.",
    )
    parser.add_argument(
        "--gray-confirmation", action="store_true",
        help="Offline S1/M8 agreement probe. Requires same_region and 0.82.",
    )
    parser.add_argument("--output")
    args = parser.parse_args()
    report = evaluate_template_dataset(
        args.dataset,
        confidence_threshold=args.confidence,
        template_scope=args.template_scope,
        tolerate_shift=args.tolerate_shift,
        wide_rerank=args.wide_rerank,
        smooth_confirmation=args.smooth_confirmation,
        excluded_template_groups=args.exclude_template_group,
        gray_confirmation=args.gray_confirmation,
    )
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        path = Path(args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(payload + "\n", encoding="utf-8")
    print(payload)


if __name__ == "__main__":
    main()
