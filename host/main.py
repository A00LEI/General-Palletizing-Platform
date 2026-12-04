import sys


if __name__ == "__main__":
    if '--config' in sys.argv:
        from pallet_host.app import main
    else:
        from pallet_host.workbench import main
    raise SystemExit(main())
