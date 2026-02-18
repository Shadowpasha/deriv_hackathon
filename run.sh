#!/bin/bash

# Ensure we are in the script directory
DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
cd "$DIR"

echo "Starting QB Bot - UI/UX Inspector..."
echo "======================================"
echo ""
echo "Frontend will call agent directly."
echo "Access the application at: http://localhost:5000"
echo ""

# Start the Flask Frontend
echo "Starting Flask Server..."
cd front-end
python3 app.py
