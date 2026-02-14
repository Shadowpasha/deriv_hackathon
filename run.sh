#!/bin/bash

echo "Starting QB Bot - UI/UX Inspector..."
echo "======================================"
echo ""
echo "Frontend will call agent directly (no separate HTTP server needed)"
echo ""
echo "Starting Flask server..."
echo "Access the application at: http://localhost:5000"
echo ""


# Start the Flask Frontend only
echo "Starting Flask Server (Frontend Only)..."
cd front-end
python3 app.py
