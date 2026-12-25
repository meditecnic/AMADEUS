"""Allow `python -m trial.smash_one_second` execution."""

from trial.smash_one_second.fuzzer import main

if __name__ == "__main__":
    raise SystemExit(main())
