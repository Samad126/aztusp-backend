"""Profile photos."""

import logging

log = logging.getLogger(__name__)


class PhotosMixin:
    """The profile photo a student uploaded to this service."""

    def save_photo(self, user_id: int, content_type: str, data: bytes) -> None:
        """Set the profile photo, replacing any earlier one."""
        with self._connect() as db:
            db.execute(
                "INSERT INTO profile_photos (user_id, content_type, data) VALUES (%s, %s, %s) "
                "ON CONFLICT (user_id) DO UPDATE SET content_type = excluded.content_type, data = excluded.data, updated_at = now()",
                (user_id, content_type, data),
            )

    def get_photo(self, user_id: int) -> tuple[str, bytes] | None:
        """The profile photo as (content type, bytes), or None if there is none."""
        with self._connect() as db:
            row = db.execute("SELECT content_type, data FROM profile_photos WHERE user_id = %s", (user_id,)).fetchone()
        return (row[0], bytes(row[1])) if row else None

    def delete_photo(self, user_id: int) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM profile_photos WHERE user_id = %s", (user_id,))
