from library.database import tables, manage

class errors:
    class usernotfound(Exception):
        def __init__(self, *args):
            super().__init__(*args)

class permissions:
    MANAGE_USERS = 1 << 0
    # FTP Perms.
    UPLOAD = 1 << 1
    DOWNLOAD = 1 << 2
    DELETE = 1 << 3

class user_account:
    def __init__(self, username:str):
        self.username = username
        self.data = self.get_record()
        if not self.data:
            raise errors.usernotfound()

    def get_record(self, no_pw:bool=True) -> tables.account:
        with manage.get_session() as session:
            user = (
                session.query(tables.account)
                .filter(tables.account.username == self.username)
                .one_or_none()
            )
            # Prevents data leak risks.
            if no_pw:
                delattr(user, "password")
        return user

    def check_password(self, password:str):
        saved_password = self.get_record(no_pw=False).password
        # TODO: Implement better checking security / password salting
        return saved_password == password