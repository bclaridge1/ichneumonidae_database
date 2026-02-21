#!/bin/bash
# Launch Ichneumonidae Database web app and open in browser

PROJECT_DIR="$(dirname "$(readlink -f "$0")")"
PORT=5000
URL="http://localhost:$PORT"

# Kill any existing instance on this port
if lsof -ti :$PORT >/dev/null 2>&1; then
    kill $(lsof -ti :$PORT) 2>/dev/null
    sleep 1
fi

# Start Flask in the background
cd "$PROJECT_DIR"
python3 admin_app.py &
SERVER_PID=$!

# Wait for the server to be ready
for i in $(seq 1 30); do
    if curl -s "$URL" >/dev/null 2>&1; then
        break
    fi
    sleep 0.3
done

# Open in default browser
xdg-open "$URL" 2>/dev/null

# Keep running until the server exits
wait $SERVER_PID
