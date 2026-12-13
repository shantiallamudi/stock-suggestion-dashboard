#!/bin/zsh
# Entry point for the com.shanti.stock-dashboard LaunchAgent.
# The key lives in the macOS Keychain (service "ainance", shared with AInance).
ANTHROPIC_API_KEY="$(/usr/bin/security find-generic-password -s ainance -a ANTHROPIC_API_KEY -w 2>/dev/null)"
[[ -n "$ANTHROPIC_API_KEY" ]] && export ANTHROPIC_API_KEY || unset ANTHROPIC_API_KEY
umask 077

cd /Users/shanti/Finance
exec /Users/shanti/Finance/.venv/bin/streamlit run dashboard.py \
    --server.headless true \
    --server.port 8501 \
    --server.address 127.0.0.1
