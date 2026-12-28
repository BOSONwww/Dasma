"""Run Dasma: `python -m dasma [folder]`.

Options:
  --daemon   start hidden in the background; later launches open instantly
  --quit     stop the background instance
  --tui      terminal version (no Qt needed; press ? inside for keys)
  --version  print the version
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))   # so it also works when started as a script


def main() -> None:
    if "--version" in sys.argv[1:]:
        from dasma import __version__
        print(f"dasma {__version__}")
        return

    if "--tui" in sys.argv[1:]:            # the terminal version: no Qt, no single-instance hand-off
        from dasma.tui.app import main as tui_main
        tui_main()
        return

    from dasma.core import ipc

    if ipc.handoff(sys.argv[1:]):          # an instance exists (or is starting): it takes this launch, we are done
        return

    from dasma.app import main as app_main

    app_main()


if __name__ == "__main__":
    main()
