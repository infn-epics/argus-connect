from fastapi import APIRouter, Depends, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import broadcasts as service
from app import views
from app.access import expected_readers
from app.auth.principal import Principal, current, person
from app.db import get_db
from app.models import BroadcastReceipt, BroadcastTarget, Channel
from app.problems import refuse
from app.ratelimit import writes
from app.schemas import BroadcastIn, BroadcastOut, BroadcastReceiptOut, BroadcastReceipts, Id

router = APIRouter(prefix="/v1/broadcasts", tags=["broadcasts"])


@router.post("", response_model=BroadcastOut, status_code=201)
def announce(body: BroadcastIn, response: Response, p: Principal = Depends(current), db: Session = Depends(get_db)):
    """Announce something: a message in each channel, a banner for whoever reads them. All of the channels or none."""
    writes(p.person_id)
    b, new = service.announce(db, p, body)
    db.commit()
    if not new:
        response.status_code = 200
        response.headers["Idempotent-Replayed"] = "true"
    ids = set(db.scalars(select(BroadcastTarget.channel_id).where(BroadcastTarget.broadcast_id == b.id)))
    return views.broadcasts(db, p.person_id, [b], ids)[0]


@router.get("/active", response_model=list[BroadcastOut])
def active(p: Principal = Depends(person), db: Session = Depends(get_db)):
    """The banners of now, newest first."""
    mine = service.readable_ids(db, p)
    return views.broadcasts(db, p.person_id, service.active(db, mine), mine)


@router.get("/{broadcast_id}", response_model=BroadcastOut)
def get(broadcast_id: Id, p: Principal = Depends(person), db: Session = Depends(get_db)):
    b, mine = service.visible(db, p, broadcast_id)
    return views.broadcasts(db, p.person_id, [b], mine)[0]


@router.post("/{broadcast_id}/seen", response_model=BroadcastOut)
def seen(broadcast_id: Id, p: Principal = Depends(person), db: Session = Depends(get_db)):
    """The banner was shown to me."""
    b, mine = service.receipt(db, p, broadcast_id, acknowledge=False)
    db.commit()
    return views.broadcasts(db, p.person_id, [b], mine)[0]


@router.post("/{broadcast_id}/acknowledge", response_model=BroadcastOut)
def acknowledge(broadcast_id: Id, p: Principal = Depends(person), db: Session = Depends(get_db)):
    """I have understood this announcement. It acknowledges no machine alarm."""
    b, mine = service.receipt(db, p, broadcast_id, acknowledge=True)
    db.commit()
    return views.broadcasts(db, p.person_id, [b], mine)[0]


@router.post("/{broadcast_id}/cancel", response_model=BroadcastOut)
def cancel(broadcast_id: Id, p: Principal = Depends(person), db: Session = Depends(get_db)):
    b, mine = service.cancel(db, p, broadcast_id)
    db.commit()
    return views.broadcasts(db, p.person_id, [b], mine)[0]


@router.get("/{broadcast_id}/receipts", response_model=BroadcastReceipts)
def receipts(broadcast_id: Id, p: Principal = Depends(person), db: Session = Depends(get_db)):
    """Who has seen and acknowledged it, and who has not yet: for its author and administrators."""
    b, _ = service.visible(db, p, broadcast_id)
    if b.author_id != p.person_id and not p.is_admin:
        raise refuse(403, "Only its author sees who acknowledged an announcement")
    expected: set[str] = set()
    for c in db.scalars(select(Channel).join(BroadcastTarget).where(BroadcastTarget.broadcast_id == b.id)):
        expected |= expected_readers(db, c)
    got = {r.person_id: r for r in db.scalars(select(BroadcastReceipt).where(BroadcastReceipt.broadcast_id == b.id))}
    who = views.people(db, expected | set(got))
    rows = [BroadcastReceiptOut(person=x, seen_at=got[i].delivered_at if i in got else None, acknowledged_at=got[i].acknowledged_at if i in got else None)
            for i, x in who.items() if i != b.author_id]
    rows.sort(key=lambda r: (r.acknowledged_at is not None, r.seen_at is not None, r.person.name.lower()))
    return BroadcastReceipts(expected=len(rows), seen=sum(r.seen_at is not None for r in rows),
                             acknowledged=sum(r.acknowledged_at is not None for r in rows), people=rows)
