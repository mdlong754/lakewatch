#!/bin/bash
# Lake Watch updater: pulls the newest lakewatch.py from GitHub and restarts the display.
#   ~/lakewatch/update.sh        get the latest version
#   ~/lakewatch/update.sh undo   go back to the previous version

REPO="mdlong754/lakewatch"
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
    # Ask GitHub for the newest commit, then download that exact version.
    # (The plain "main" link can serve a copy up to 5 minutes old.)
    SHA=$(curl -fsSL "https://api.github.com/repos/$REPO/commits/main" 2>/dev/null | grep -m1 '"sha"' | cut -d'"' -f4)
    REF=${SHA:-main}
    BASE="https://raw.githubusercontent.com/$REPO/$REF"
    echo "Downloading the latest lakewatch.py (${REF:0:7})..."
    if ! curl -fsSL "$BASE/lakewatch.py" -o lakewatch.py.new; then
        rm -f lakewatch.py.new
        echo "Download failed (no internet, or the GitHub link changed). Nothing changed."
        exit 1
    fi
    # keep this script itself current too
    if curl -fsSL "$BASE/update.sh" -o update.sh.new 2>/dev/null && bash -n update.sh.new 2>/dev/null; then
        cmp -s update.sh.new update.sh || { mv update.sh.new update.sh; chmod +x update.sh; }
    fi
    rm -f update.sh.new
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
