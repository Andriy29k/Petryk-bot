import os
import sys

# Config must be set before `common` is imported: in-memory DB, owner id 1.
os.environ["BOT_TOKEN"] = "test-token"
os.environ["OWNER_ID"] = "1"
os.environ["MEMBER_IDS"] = "7, 8"
os.environ["DB_PATH"] = ":memory:"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
