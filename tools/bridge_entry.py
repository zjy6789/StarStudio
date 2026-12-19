"""Entry point for the self-contained Windows runtime."""
from tools.start_bridge import main

if __name__ == '__main__':
    from multiprocessing import freeze_support
    freeze_support()
    main()
