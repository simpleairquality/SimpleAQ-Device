from . import LocalStorage

class LocalDummy(LocalStorage): 
  def __init__(self):
    super().__init__()

  def countrecords(self):
    return 0 

  def deleterecord(self, record_id):
    pass

  def getcursor(self):
    raise NotImplementedError("No cursor can be returned because the storage dummy is not a databaase.")

  def getrecent(self, num):
    raise NotImplementedError("No data can be returned because the storage dummy is not a databaase.")

  def getbatch(self, num):
    raise NotImplementedError("No data can be returned because the storage dummy is not a databaase.")

  def deleteall(self):
    pass

  def writejson(self, json_message):
    pass

  def getmarked(self, key):
    return []

  def rewrite(self, replaced, deleted):
    pass

  def close(self):
    pass

  def __enter__(self):
    return self

  def __exit__(self, type, value, traceback):
    pass

  

