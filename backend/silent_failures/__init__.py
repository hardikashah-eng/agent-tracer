"""Labelled silent-failure set and a deterministic evaluation harness for agent-tracer's detectors.

    from backend.silent_failures import load_dataset, evaluate
    report = evaluate(load_dataset())          # precision and recall per failure mode

    python -m backend.silent_failures validate
    python -m backend.silent_failures evaluate --markdown

See docs/SILENT_FAILURES.md for the label definitions.
"""
from .dataset import (
    DATASET_NAME,
    DATASET_PATH,
    DATASET_SHA256,
    FAILURE_MODES,
    LABEL_SCHEMA,
    MODES,
    DatasetError,
    load_dataset,
    summarize,
    validate_run,
    validate_runs,
)
from .evaluate import ENGINE, Detector, default_detectors, evaluate, to_markdown

__all__ = ['DATASET_NAME', 'DATASET_PATH', 'DATASET_SHA256', 'ENGINE', 'FAILURE_MODES', 'LABEL_SCHEMA', 'MODES',
           'DatasetError', 'Detector', 'default_detectors', 'evaluate', 'load_dataset', 'summarize', 'to_markdown',
           'validate_run', 'validate_runs']
