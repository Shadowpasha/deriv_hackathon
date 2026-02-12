#!/bin/bash

echo "Starting QB Bot - UI/UX Inspector..."
echo "======================================"
echo ""
echo "Frontend will call agent directly (no separate HTTP server needed)"
echo ""
echo "Starting Flask server..."
echo "Access the application at: http://localhost:5000"
echo ""

cd front-end && python3 app.py
