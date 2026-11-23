from typing import Optional
class User:
    name = "a"
def find_user(uid):
    if uid:
        return User()
    return None
def typed(uid) -> Optional[User]:
    return None
class Repo:
    def get(self, k) -> Optional[str]:
        return None
    def raw(self, k):
        if k:
            return 1
        return None
