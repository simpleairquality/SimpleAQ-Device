import contextlib
import json
import os
import sqlite3

from . import LocalStorage 


class LocalSqlite(LocalStorage): 
  def __init__(self, db_path):
    super().__init__()
    self.db_path = db_path
    self.db_conn = None

  def countrecords(self):
    with contextlib.closing(self.db_conn.cursor()) as cursor:
      result = cursor.execute("SELECT COUNT(*) FROM data")
      return result.fetchone()[0]

  def deleterecord(self, record_id):
    with contextlib.closing(self.db_conn.cursor()) as delete_cursor:
      delete_cursor.execute("DELETE FROM data WHERE id=?", (record_id,))
      self.db_conn.commit()

  def deleteall(self):
    with contextlib.closing(self.db_conn.cursor()) as cursor:
      cursor.execute("DELETE FROM data")
      self.db_conn.commit()

  # This cursor returns all and MUST be closed by the caller.
  def getcursor(self):
    cursor = self.db_conn.cursor()
    cursor.execute("SELECT * FROM data")

    return cursor

  # Get the most recent num records.
  def getrecent(self, num):
    with contextlib.closing(self.db_conn.cursor()) as cursor:
      cursor.execute("SELECT * FROM data ORDER BY id DESC LIMIT ?", (num,))
      rows = cursor.fetchall()

      return rows

  # Get a batch of up to num records for upload: mostly the newest, so fresh
  # data lands promptly after an outage, with some of the oldest mixed in, so
  # a large backlog cannot starve old rows indefinitely (rows over 100 days
  # old were observed draining in Aug 2026).
  def getbatch(self, num):
    oldest_share = num // 5
    with contextlib.closing(self.db_conn.cursor()) as cursor:
      cursor.execute("SELECT * FROM data ORDER BY id DESC LIMIT ?", (num - oldest_share,))
      newest = cursor.fetchall()
      cursor.execute("SELECT * FROM data ORDER BY id ASC LIMIT ?", (oldest_share,))
      oldest = cursor.fetchall()

    seen = set()
    rows = []
    for row in newest + oldest:
      if row[0] not in seen:
        seen.add(row[0])
        rows.append(row)
    return rows

  def writejson(self, json_message):
    with contextlib.closing(self.db_conn.cursor()) as cursor:
      cursor.execute("INSERT INTO data (json) VALUES(?)", (json.dumps(json_message),))
      self.db_conn.commit()

  # The rows whose JSON has `key` (with its quotes) in it.  LIKE may also
  # match a few rows without it (_ matches any character), so callers check.
  def getmarked(self, key):
    with contextlib.closing(self.db_conn.cursor()) as cursor:
      cursor.execute("SELECT * FROM data WHERE json LIKE ?", ('%"' + key + '"%',))
      return cursor.fetchall()

  # Replaces the JSON of some rows, (id, JSON text) pairs, and deletes others,
  # in one transaction.
  def rewrite(self, replaced, deleted):
    with contextlib.closing(self.db_conn.cursor()) as cursor:
      cursor.executemany("UPDATE data SET json=? WHERE id=?", [(text, row_id) for row_id, text in replaced])
      cursor.executemany("DELETE FROM data WHERE id=?", [(row_id,) for row_id in deleted])
      self.db_conn.commit()

  def __enter__(self):
    # There needs to actually be a place to put the data.
    os.makedirs(os.path.dirname(self.db_path), exist_ok=True)

    # Create a connection.  This will be closed later in __exit__.
    self.db_conn = sqlite3.connect(self.db_path)

    # Maybe create the table.
    with contextlib.closing(self.db_conn.cursor()) as cursor:
      cursor.execute("CREATE TABLE IF NOT EXISTS data(id INTEGER PRIMARY KEY AUTOINCREMENT, json TEXT)")
      self.db_conn.commit()

    return self

  def __exit__(self, type, value, traceback):
    if self.db_conn:
      self.db_conn.close()
