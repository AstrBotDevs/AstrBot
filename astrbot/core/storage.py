"""Default storage shared by the host and plugins.

Keep these objects stable for plugins that import them before startup.
The core lifecycle initializes the database before flushing queued preferences.
"""

from astrbot.core.db.sqlite import SQLiteDatabase
from astrbot.core.utils.shared_preferences import SharedPreferences

db_helper = SQLiteDatabase()
sp = SharedPreferences(db_helper)
