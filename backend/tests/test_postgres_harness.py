from amoeba_migrate.postgres import temporary_postgres


def test_temporary_postgres_is_isolated_and_removed():
    with temporary_postgres(database_name="amoeba_test") as database:
        data_directory = database.data_directory
        with database.connection.cursor() as cursor:
            cursor.execute("select current_database()")
            assert cursor.fetchone() == ("amoeba_test",)

    assert not data_directory.exists()
