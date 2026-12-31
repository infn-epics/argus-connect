from typing import Optional

from sqlalchemy.orm import Session

from app.auth.principal import Principal
from app.logs import request_id
from app.models import AuditEntry


def audit(db: Session, p: Optional[Principal], action: str, kind: str, object_id: str, channel_id: Optional[str] = None, /,
          **data) -> None:
    """In the transaction of what it records: both happen or neither. Never the text of a message."""
    db.add(AuditEntry(actor_id=p.person_id if p else None, actor_account=p.account if p else "system", action=action, object_kind=kind,
                      object_id=str(object_id), channel_id=channel_id, data=data, request_id=request_id.get() or None))
