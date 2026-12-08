"""Entry point of the packaged Spinlock: the Python app, with frames drawn by the Rust engine.

If the engine library cannot be loaded, the Python renderer draws the same frames instead.
``spinlock --engine-version`` prints the loaded engine's version (the release smoke test).
"""
import sys


def main():
    try:
        import spinlock_native

        spinlock_native.install()
        engine, problem = spinlock_native.engine().version, None
    except Exception as error:  # noqa: BLE001 - any failure here just means "draw with Python"
        engine, problem = None, error
    if sys.argv[1:] == ["--engine-version"]:
        print(engine or f"no engine: {problem}")
        return 0 if engine else 1

    from spinlock.__main__ import main as spinlock_main

    return spinlock_main()


if __name__ == "__main__":
    sys.exit(main())
