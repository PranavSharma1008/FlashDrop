#!/bin/zsh

# Move to the folder containing this script
cd "$(dirname "$0")" || exit 1

# Check virtual environment
if [ ! -f ".venv/bin/python" ]; then
    echo "Python environment missing. Run setup first."
    exit 1
fi

# Start FlashDrop
exec ".venv/bin/python" app.py
