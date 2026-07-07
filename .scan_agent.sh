#!/bin/zsh
# Entry point for the com.shanti.stock-scan LaunchAgent.
# launchd doesn't source ~/.zshrc, so pull the API key from there — it enables
# the Claude-written morning brief (the scan itself works without it).
eval "$(grep '^export ANTHROPIC_API_KEY=' ~/.zshrc)"

cd /Users/shanti/Finance
exec /Users/shanti/Finance/.venv/bin/python morning_scan.py
