import psycopg


def allowed_page_ids_for_user(
    database_url: str,
    user_id: str,
    workspace_id: str,
    role: str,
) -> set[str] | None:
    """Return accessible page ids for a regular member; None means unrestricted (admin)."""
    if role == "admin":
        return None
    if not database_url:
        return None
    try:
        with psycopg.connect(database_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT p.id::text
                    FROM pages p
                    WHERE p.workspace_id = %s AND p.deleted_at IS NULL
                      AND (
                        EXISTS (
                          SELECT 1 FROM space_members sm
                          WHERE sm.space_id = p.space_id AND sm.deleted_at IS NULL
                            AND (
                              sm.user_id = %s
                              OR sm.group_id IN (SELECT gu.group_id FROM group_users gu WHERE gu.user_id = %s)
                            )
                        )
                        OR EXISTS (
                          SELECT 1 FROM spaces s
                          WHERE s.id = p.space_id AND s.deleted_at IS NULL AND s.visibility = 'open'
                        )
                      )
                      AND NOT EXISTS (
                        SELECT 1 FROM page_access pa
                        WHERE pa.page_id = p.id AND pa.access_level = 'restricted'
                          AND NOT EXISTS (
                            SELECT 1 FROM page_permissions pp
                            WHERE pp.page_access_id = pa.id
                              AND (
                                pp.user_id = %s
                                OR pp.group_id IN (SELECT gu.group_id FROM group_users gu WHERE gu.user_id = %s)
                                OR EXISTS (
                                  SELECT 1 FROM space_members sm2
                                  WHERE sm2.space_id = p.space_id AND sm2.deleted_at IS NULL
                                    AND sm2.user_id = %s AND sm2.role = 'admin'
                                )
                              )
                          )
                      )
                    """,
                    (
                        workspace_id,
                        user_id,
                        user_id,
                        user_id,
                        user_id,
                        user_id,
                    ),
                )
                return {row[0] for row in cur.fetchall()}
    except Exception:
        return set()
