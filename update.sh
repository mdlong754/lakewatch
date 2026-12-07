#!/bin/bash
# Lake Watch updater: pulls the newest lakewatch.py from GitHub and restarts the display.
#   ~/lakewatch/update.sh        get the latest version
#   ~/lakewatch/update.sh undo   go back to the previous version

URL="https://raw.githubusercontent.com/mdlong754/lakewatch/main/lakewatch.py"
DIR="$HOME/lakewatch"
cd "$DIR" || { echo "Can't find $DIR"; exit 1; }

if [ "$1" = "undo" ]; then
    if [ ! -f lakewatch.py.bak ]; then
        echo "No previous version saved. Nothing changed."
        exit 1
    fi
    cp lakewatch.py lakewatch.py.undone
    cp lakewatch.py.bak lakewatch.py
    echo "Previous version restored. Restarting the display in 5 seconds..."
else
    echo "Downloading the latest lakewatch.py..."
    if ! curl -fsSL -H "Cache-Control: no-cache" "$URL?nocache=$(date +%s)" -o lakewatch.py.new; then
        rm -f lakewatch.py.new
        echo "Download failed (no internet, or the GitHub link changed). Nothing changed."
        exit 1
    fi
    if ! python3 -c "import ast,sys; ast.parse(open(sys.argv[1]).read())" lakewatch.py.new 2>/dev/null; then
        rm -f lakewatch.py.new
        echo "The downloaded file has an error in it. Nothing changed; the display keeps the old version."
        exit 1
    fi
    if cmp -s lakewatch.py.new lakewatch.py; then
        rm -f lakewatch.py.new
        echo "Already up to date. Nothing to do."
        exit 0
    fi
    cp lakewatch.py lakewatch.py.bak
    mv lakewatch.py.new lakewatch.py
    echo "Updated. The old version is saved; run '~/lakewatch/update.sh undo' to go back."
    echo "Restarting the display in 5 seconds..."
fi

sleep 5
sudo reboot
