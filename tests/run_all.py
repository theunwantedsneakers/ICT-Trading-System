"""
tests/run_all.py
================
Runs the full test suite without requiring pytest.

Usage:
    python tests/run_all.py                    # all tests
    python tests/run_all.py --no-live          # skip AI call tests
    python tests/run_all.py --only config      # only test_config.py
    python tests/run_all.py --only cli         # only test_main_cli.py

Exit code: 0 if all pass, 1 if any fail.

Also importable — used by each test file's __main__ block:
    from run_all import run_class
    run_class(MyTestClass)
"""

from __future__ import annotations

import sys
import time
import traceback
import importlib
from pathlib import Path
from typing import Type

# ensure project root is on the path
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(Path(__file__).parent))

SEP = "─" * 68


# ─────────────────────────────────────────────────────────────────────────────
# Core runner
# ─────────────────────────────────────────────────────────────────────────────

def run_method(instance, method_name: str) -> tuple[bool, str, float]:
    """
    Run a single test method.
    Returns (passed, error_message, duration_seconds).
    """
    method = getattr(instance, method_name)
    t0 = time.perf_counter()
    try:
        method()
        return True, "", time.perf_counter() - t0
    except AssertionError as e:
        return False, f"AssertionError: {e}", time.perf_counter() - t0
    except Exception as e:
        tb = traceback.format_exc()
        return False, f"{type(e).__name__}: {e}\n{tb}", time.perf_counter() - t0


def run_class(cls: Type, verbose: bool = True) -> tuple[int, int]:
    """
    Run all test_* methods in a class.
    Returns (passed, total).
    """
    instance = cls()
    test_methods = sorted(m for m in dir(cls) if m.startswith("test_"))

    if not test_methods:
        if verbose:
            print(f"  [{cls.__name__}] — no test methods found")
        return 0, 0

    passed = 0
    failed = 0

    if verbose:
        print(f"\n  {cls.__name__}")

    for method_name in test_methods:
        # Call setup_method if it exists
        if hasattr(instance, "setup_method"):
            try:
                instance.setup_method()
            except Exception as e:
                if verbose:
                    print(f"    ✗ {method_name}  [setup_method failed: {e}]")
                failed += 1
                continue

        ok, err, duration = run_method(instance, method_name)
        label = method_name.replace("test_", "").replace("_", " ")

        if ok:
            passed += 1
            if verbose:
                print(f"    ✓ {label}  ({duration*1000:.0f}ms)")
        else:
            failed += 1
            if verbose:
                first_line = err.split("\n")[0]
                print(f"    ✗ {label}")
                print(f"      {first_line}")

    return passed, passed + failed


def run_module(module_name: str, verbose: bool = True) -> tuple[int, int]:
    """
    Import a test module and run all TestXxx classes in it.
    Returns (passed, total).
    """
    try:
        mod = importlib.import_module(module_name)
    except Exception as e:
        print(f"\n  ERROR importing {module_name}: {e}")
        return 0, 1

    test_classes = [
        getattr(mod, name)
        for name in dir(mod)
        if name.startswith("Test") and isinstance(getattr(mod, name), type)
    ]

    if not test_classes:
        print(f"  [{module_name}] — no TestXxx classes found")
        return 0, 0

    if verbose:
        print(f"\n{SEP}")
        print(f"  {module_name}")
        print(f"{SEP}")

    total_passed = 0
    total_tests  = 0
    for cls in test_classes:
        p, t = run_class(cls, verbose)
        total_passed += p
        total_tests  += t

    return total_passed, total_tests


# ─────────────────────────────────────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────────────────────────────────────

# All modules in order (non-live first)
ALL_MODULES = [
    "test_config",
    "test_news_fetcher",
    "test_ict_engine",
    "test_mtf_and_setups",
    "test_main_cli",
    "test_risk_and_monitor",
]

LIVE_MODULES = [
    "test_news_fetcher_live",
]


def main() -> int:
    args = sys.argv[1:]
    skip_live = "--no-live" in args
    only = None
    if "--only" in args:
        idx = args.index("--only")
        if idx + 1 < len(args):
            only = args[idx + 1]

    modules_to_run = ALL_MODULES if not only else [m for m in ALL_MODULES if only in m]
    if not skip_live and only is None:
        modules_to_run = modules_to_run + LIVE_MODULES
    elif not skip_live and only:
        modules_to_run += [m for m in LIVE_MODULES if only in m]

    print(f"\n{'='*68}")
    print(f"  ICT TRADING SYSTEM — TEST SUITE")
    print(f"  Python {sys.version.split()[0]}   |   {len(modules_to_run)} modules")
    if skip_live:
        print(f"  Live AI tests: SKIPPED (--no-live)")
    print(f"{'='*68}")

    t_start = time.perf_counter()
    grand_passed = 0
    grand_total  = 0

    for mod_name in modules_to_run:
        p, t = run_module(mod_name)
        grand_passed += p
        grand_total  += t

    duration = time.perf_counter() - t_start
    grand_failed = grand_total - grand_passed

    print(f"\n{'='*68}")
    if grand_failed == 0:
        print(f"  ✓ ALL {grand_passed} TESTS PASSED  ({duration:.1f}s)")
    else:
        print(f"  ✗ {grand_failed} FAILED  /  {grand_passed} passed  /  {grand_total} total  ({duration:.1f}s)")
    print(f"{'='*68}\n")

    return 0 if grand_failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
