from abc import ABC, abstractmethod

class LocalStorage(ABC): 
  def __init__(self):
    pass

  @abstractmethod
  def countrecords(self):
    pass

  @abstractmethod
  def deleterecord(self, record_id):
    pass

  @abstractmethod
  def getcursor(self):
    pass

  @abstractmethod
  def getrecent(self, num):
    pass

  @abstractmethod
  def getbatch(self, num):
    pass

  @abstractmethod
  def deleteall(self):
    pass

  @abstractmethod
  def writejson(self, json_message):
    pass

  # The rows whose JSON has `key` (with its quotes) in it.
  @abstractmethod
  def getmarked(self, key):
    pass

  # Replaces the JSON of some rows, (id, JSON text) pairs, and deletes others.
  @abstractmethod
  def rewrite(self, replaced, deleted):
    pass

  def __enter__(self):
    return self

  def __exit__(self, type, value, traceback):
    pass
