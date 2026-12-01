import pymysql
from django.db.backends.mysql.base import DatabaseWrapper

pymysql.version_info = (2, 2, 1, "final", 0)
pymysql.install_as_MySQLdb()

DatabaseWrapper.check_database_version_supported = lambda self: None