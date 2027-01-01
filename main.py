from config import IN_DOCKER, load_config
import signal
import sys
import headless
import maintenance
import webserver


if __name__ == "__main__":
    # Check if the first argument is "headless" to launch the server
    if len(sys.argv) > 1 and sys.argv[1].lower() == 'headless':
        # Run the Flask web server when specified
        print("Starting Flask web server in headless mode...")
        headless.watch_for_crashes()
        try:
            headless.use_time_zone()
        except ValueError as error:
            print(error)
        chosen = webserver.settings(load_config(), window=False)
        # First, so that a second copy of the program doesn't start tuning too.
        problem = webserver.server.start(headless.app, chosen)
        if problem:
            sys.exit(problem)
        headless.note_start("without a window")
        # Docker and systemd stop a program with this signal. It then ends like with Ctrl+C.
        signal.signal(signal.SIGTERM, signal.default_int_handler)
        if not IN_DOCKER:               # it only knows the container's own address
            print(f"Open {webserver.server.url} in a browser. Press Ctrl+C to stop.")
        if chosen.network and not chosen.ask_password:
            print("Warning: the page has no password. Anyone on your network can change your "
                  "miners' settings.")
        try:
            headless.start_readings()
            if load_config().get("auto_start_autotuner", False):
                headless._start_autotuning_core()
            webserver.server.wait()
        except KeyboardInterrupt:
            pass
        headless.note("Closed.")
    elif not maintenance.show_open_window():
        # Two copies would tune the same miners. The exe of an older version may not see it.
        # Run the desktop autotuning app by default. Loaded only here: a server
        # running the web version may have no tkinter.
        from gui import BitaxeAutotuningApp
        headless.watch_for_crashes()
        headless.note_start("with its window")
        try:
            app = BitaxeAutotuningApp()
            app.run()
        except KeyboardInterrupt:
            print("\nProgram interrupted and exiting cleanly...")