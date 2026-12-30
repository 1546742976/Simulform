"""Dedicated entry point for both the desktop and the console bootloader."""

from multiprocessing import freeze_support

from simulform.__main__ import main

if __name__ == "__main__":
    freeze_support()
    raise SystemExit(main())
