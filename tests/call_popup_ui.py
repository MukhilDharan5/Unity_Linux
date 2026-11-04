#!/usr/bin/env python3
"""Compatibility entry point for the independent Unity Phone UI validation."""
import runpy
from pathlib import Path
runpy.run_path(str(Path(__file__).resolve().parents[2]/'Unity_Phone/linux/tests/test_ui.py'),run_name='__main__')
