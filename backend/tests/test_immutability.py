import uuid

import psycopg2
import pytest


def test_audit_events_are_immutable(clean_database):
    with clean_database:
        with clean_database.cursor() as cursor:
            event_id = uuid.uuid4()
            cursor.execute(
                """
                INSERT INTO amoeba.audit_events (
                    id, actor_type, action_key, append_sequence, hash_format, event_hash
                )
                VALUES (%s, 'system', 'test.event', 1, 'amoeba.audit-event/legacy-v0', %s)
                """,
                (event_id, b"hash"),
            )
            with pytest.raises(psycopg2.errors.RaiseException):
                cursor.execute(
                    "UPDATE amoeba.audit_events SET action_key = 'changed' WHERE id = %s",
                    (event_id,),
                )


def test_imported_manufacturing_rows_are_immutable(clean_database):
    with clean_database:
        with clean_database.cursor() as cursor:
            business_id = uuid.uuid4()
            product_id = uuid.uuid4()
            order_id = uuid.uuid4()
            cursor.execute(
                """
                INSERT INTO amoeba.businesses (
                    id, legal_name, display_name, slug, status
                )
                VALUES (%s, 'Manufacturing', 'Manufacturing', %s, 'active')
                """,
                (business_id, f"manufacturing-{business_id}"),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.products (
                    id, business_id, product_type, name
                )
                VALUES (%s, %s, 'product', 'Imported Product')
                """,
                (product_id, business_id),
            )
            cursor.execute(
                """
                INSERT INTO amoeba.manufacturing_orders (
                    id, business_id, manufacturing_order_number, product_id,
                    quantity_planned, imported_read_only
                )
                VALUES (%s, %s, 'MO-1', %s, 1, true)
                """,
                (order_id, business_id, product_id),
            )
            with pytest.raises(psycopg2.errors.RaiseException):
                cursor.execute(
                    """
                    UPDATE amoeba.manufacturing_orders
                    SET quantity_planned = 2
                    WHERE id = %s
                    """,
                    (order_id,),
                )
