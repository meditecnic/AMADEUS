"""Assistant words spoken while attached or fetched material was in the conversation (O2)."""

MATERIAL_DIARY_STANDIN = "（相手が渡した資料や読んだページについて話した。資料の中身はここには残さない。）"


async def material_start(history_db, conversation_id: str) -> int | None:
    row = await (await history_db.execute(
        """SELECT MIN(message_id) AS first_id FROM (
               SELECT message_id FROM attachments
                WHERE conversation_id=? AND message_id IS NOT NULL
                  AND (kind != 'image' OR delivered IS NULL OR delivered != 0)
               UNION ALL
               SELECT message_id FROM message_sheets WHERE conversation_id=? AND kind='sources'
           )""",
        (conversation_id, conversation_id),
    )).fetchone()
    return None if row["first_id"] is None else int(row["first_id"])


def said_with_material(start: int | None, message_id: int) -> bool:
    return start is not None and int(message_id) >= start
