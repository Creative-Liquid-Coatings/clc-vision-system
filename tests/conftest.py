"""Automated tests run with the development cameras enabled (synthetic test camera, image-folder replay).

A real station never has them: clcvision.acquisition.registry.dev_cameras_enabled() is False unless the environment
sets CLCV_DEV_CAMERAS=1 (tests/test_acq_registry.py checks the default).
"""
import os

os.environ.setdefault("CLCV_DEV_CAMERAS", "1")
