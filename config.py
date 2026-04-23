# This module is retained for backwards compatibility.
# Configuration is now loaded from .env + config.yaml via config_manager.py.
from config_manager import load_config

dev = load_config
