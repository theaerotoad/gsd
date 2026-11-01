import os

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
    CACHE_FILE = os.environ.get("GSD_CACHE", "/tmp/gsd_cache.json")