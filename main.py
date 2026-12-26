from headless import app, _start_autotuning_core
from config import load_config
import sys
import maintenance
import webserver


if __name__ == "__main__":
    # Check if the first argument is "headless" to launch the server
    if len(sys.argv) > 1 and sys.argv[1].lower() == 'headless':
        # Run the Flask web server when specified
        print("Starting Flask web server in headless mode...")
        chosen = webserver.settings(load_config(), window=False)
        # First, so that a second copy of the program doesn't start tuning too.
        problem = webserver.server.start(app, chosen)
        if problem:
            sys.exit(problem)
        print(f"Open {webserver.server.url} in a browser. Press Ctrl+C to stop.")
        if chosen.network and not chosen.ask_password:
            print("Warning: the page has no password. Anyone on your network can change your "
                  "miners' settings.")
        if load_config().get("auto_start_autotuner", False):
            _start_autotuning_core()
        webserver.server.wait()
    elif not maintenance.show_open_window():
        # Two copies would tune the same miners. The exe of an older version may not see it.
        # Run the desktop autotuning app by default. Loaded only here: a server
        # running the web version may have no tkinter.
        from gui import BitaxeAutotuningApp
        try:
            app = BitaxeAutotuningApp()
            app.run()
        except KeyboardInterrupt:
            print("\nProgram interrupted and exiting cleanly...")