import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from app.database.models import Base


@pytest.mark.parametrize("table", Base.metadata.sorted_tables, ids=lambda table: table.name)
def test_table_compiles_for_postgres(table):
    dialect = postgresql.dialect()

    ddl = str(CreateTable(table).compile(dialect=dialect))

    assert ddl.strip().startswith(f"CREATE TABLE {table.name} (")
    for index in table.indexes:
        assert index.name in str(CreateIndex(index).compile(dialect=dialect))
