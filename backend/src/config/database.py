from sqlalchemy import create_engine, event
from sqlalchemy.pool import StaticPool
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .settings import DATABASE_URL


class Base(DeclarativeBase):
    pass


_memory_database = ':memory:' in DATABASE_URL or DATABASE_URL in {'sqlite://', 'sqlite:///:memory:'}
engine_kwargs = {'pool_pre_ping': True}
if _memory_database:
    engine_kwargs.update(connect_args={'check_same_thread': False}, poolclass=StaticPool)
engine = create_engine(DATABASE_URL, **engine_kwargs)
Session = sessionmaker(bind=engine, expire_on_commit=False)


@event.listens_for(engine, 'connect')
def configure_sqlite(connection, _):
    if engine.dialect.name == 'sqlite':
        connection.execute('PRAGMA foreign_keys = ON')
        connection.execute('PRAGMA busy_timeout = 5000')


def session_scope():
    with Session() as session:
        yield session
