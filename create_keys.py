import os

key = "Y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"

path = os.path.expanduser("~/.ict_keys")

with open(path, "w") as f:
    f.write(f"anthropic_api_key={key}\n")

print(f"Saved key to {path}")
