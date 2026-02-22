import os
import urllib.request
import sys

# Configuration
VENDOR_DIR = os.path.join("public", "vendor")

# We use UNPKG as a more reliable CDN for this specific file structure
FILES = {
    # Core Library
    "sqlite3.js": "https://cdn.jsdelivr.net/npm/@sqlite.org/sqlite-wasm@3.51.1-build2/sqlite-wasm/jswasm/sqlite3.js",
    "sqlite3.wasm": "https://cdn.jsdelivr.net/npm/@sqlite.org/sqlite-wasm@3.51.1-build2/sqlite-wasm/jswasm/sqlite3.wasm",
    "sqlite3-worker1.js": "https://cdn.jsdelivr.net/npm/@sqlite.org/sqlite-wasm@3.51.1-build2/sqlite-wasm/jswasm/sqlite3-worker1.js",
    "sqlite3-worker1-promiser.js": "https://cdn.jsdelivr.net/npm/@sqlite.org/sqlite-wasm@3.51.1-build2/sqlite-wasm/jswasm/sqlite3-worker1-promiser.js",
    "sqlite3-opfs-async-proxy.js": "https://cdn.jsdelivr.net/npm/@sqlite.org/sqlite-wasm@3.51.1-build2/sqlite-wasm/jswasm/sqlite3-opfs-async-proxy.js",
    
    # Tailwind
    "tailwindcss.js": "https://cdn.tailwindcss.com/3.4.1",
    
    # Remix Icon (Webfont)
    "remixicon.css": "https://cdn.jsdelivr.net/npm/remixicon@4.1.0/fonts/remixicon.css",
    "remixicon.woff2": "https://cdn.jsdelivr.net/npm/remixicon@4.1.0/fonts/remixicon.woff2",
    
    # SmartDate.js (NLP Date Parsing + Rrule)
    # NOTE: Since this is a custom library, you must provide the file manually or host it.
    "smartdate.js": "https://example.com/PLACEHOLDER_FOR_SMARTDATE_JS"
}

def setup_vendor():
    if not os.path.exists(VENDOR_DIR):
        print(f"Creating directory: {VENDOR_DIR}")
        os.makedirs(VENDOR_DIR)

    print(f"Downloading vendor files to {VENDOR_DIR}...")

    for filename, url in FILES.items():
        file_path = os.path.join(VENDOR_DIR, filename)
        
        # Always attempt download if file is small (likely broken) or missing
        should_download = True
        if os.path.exists(file_path):
            size = os.path.getsize(file_path)
            if size > 1000: # Arbitrary small size to detect failed downloads containing 404 text
                print(f"File {filename} exists ({size} bytes). Skipping.")
                should_download = False
            else:
                print(f"File {filename} exists but seems broken ({size} bytes). Redownloading.")

        if should_download:
            print(f"Downloading {filename} from {url}...")
            try:
                req = urllib.request.Request(
                    url, 
                    data=None, 
                    headers={'User-Agent': 'Mozilla/5.0'}
                )
                with urllib.request.urlopen(req) as response, open(file_path, 'wb') as out_file:
                    out_file.write(response.read())
                print(f"Successfully downloaded {filename}")
            except Exception as e:
                print(f"FAILED to download {filename}: {e}")
                if filename == "smartdate.js":
                    print("!!! ACTION REQUIRED: Please place 'smartdate.js' in public/vendor/ manually !!!")

if __name__ == "__main__":
    setup_vendor()