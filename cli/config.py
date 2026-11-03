import os
import hashlib

class Config:
    """
    Centralized configuration for the GSD CLI.
    Driven by environment variables to allow seamless integration 
    into other terminal workflows or the MCP client itself.
    """
    URL = os.environ.get("GSD_URL", "http://localhost:8001")
    USER = os.environ.get("GSD_USER", "default")
    TOKEN = os.environ.get("GSD_TOKEN", "")
    
    # Cache location for metadata (Projects & Labels)
    # Automatically isolated by URL and User to prevent cross-environment contamination
    _env_hash = hashlib.md5(f"{URL}_{USER}".encode()).hexdigest()[:8]
    CACHE_FILE = os.environ.get("GSD_CACHE", f"/tmp/gsd_cache_{_env_hash}.json")