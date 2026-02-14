#!/bin/bash
# Startup script for UI Agent Testing API and Web Interface
# This script starts both the FastAPI backend and Flask front-end

echo "================================================"
echo "UI Agent Testing - Starting Services"
echo "================================================"
echo ""

# Get the directory where this script is located
SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$SCRIPT_DIR"

echo "[1/2] Starting FastAPI Backend (Port 8000)..."
echo ""
python3 api.py &
FASTAPI_PID=$!

sleep 3

echo "[2/2] Starting Flask Front-end (Port 5000)..."
echo ""
cd front-end
python3 app.py &
FLASK_PID=$!

cd "$SCRIPT_DIR"

echo ""
echo "================================================"
echo "Services Started Successfully!"
echo "================================================"
echo "FastAPI Backend: http://localhost:8000"
echo "FastAPI Docs:    http://localhost:8000/docs"
echo "Flask Frontend:  http://localhost:5000"
echo "================================================"
echo ""
echo "Process IDs:"
echo "  FastAPI: $FASTAPI_PID"
echo "  Flask:   $FLASK_PID"
echo ""
echo "To stop services, run:"
echo "  kill $FASTAPI_PID $FLASK_PID"
echo ""

# Wait for both processes
wait
