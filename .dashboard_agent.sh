#!/bin/zsh
# Entry point for the com.shanti.stock-dashboard LaunchAgent.
# launchd doesn't source ~/.zshrc, so pull the API key from there to keep
# the secret in one place.
eval "$(grep '^export ANTHROPIC_API_KEY=' ~/.zshrc)"

cd /Users/shanti/Finance
exec /Users/shanti/Finance/.venv/bin/streamlit run dashboard.py \
    --server.headless true \
    --server.port 8501
