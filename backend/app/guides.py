from uuid import UUID
from fastapi import APIRouter, Depends, Query
from .deps import fail, get_db

router = APIRouter()
SORTS = {"rating": "g.rating_avg DESC, g.review_count DESC", "price": "g.price_per_day ASC", "newest": "u.created_at DESC"}
PER_PAGE = 10
CARD = "u.id, u.name, g.areas_covered, g.languages, g.price_per_day, g.rating_avg, g.review_count, g.experience_years"

@router.get("/guides")
def search_guides(area: str | None = Query(default=None, max_length=100), language: str | None = None,
                  min_rating: float = Query(default=0, ge=0, le=5), sort: str = "rating",
                  page: int = Query(default=1, ge=1), conn=Depends(get_db)):
    if sort not in SORTS: fail(422, "Sort must be rating, price or newest")
    area = (area or "").strip() or None
    where = """g.verification_status='verified' AND u.status='active'                                   -- BR-03
      AND (%(a)s::text IS NULL OR strpos(lower(u.name), lower(%(a)s)) > 0
           OR EXISTS (SELECT 1 FROM unnest(g.areas_covered) x WHERE strpos(lower(x), lower(%(a)s)) > 0))
      AND (%(l)s::text IS NULL OR EXISTS (SELECT 1 FROM unnest(g.languages) y WHERE lower(y) = lower(%(l)s)))
      AND g.rating_avg >= %(r)s"""
    p = {"a": area, "l": language or None, "r": min_rating, "o": (page - 1) * PER_PAGE}
    total = conn.execute(f"SELECT count(*) AS n FROM guide_profiles g JOIN users u ON u.id=g.user_id WHERE {where}", p).fetchone()["n"]
    rows = conn.execute(f"SELECT {CARD} FROM guide_profiles g JOIN users u ON u.id=g.user_id WHERE {where} "
                        f"ORDER BY {SORTS[sort]} LIMIT {PER_PAGE} OFFSET %(o)s", p).fetchall()
    return {"items": rows, "page": page, "per_page": PER_PAGE, "total": total}

@router.get("/guides/{guide_id}")
def guide_profile(guide_id: UUID, conn=Depends(get_db)):
    g = conn.execute(f"""SELECT {CARD}, g.bio FROM guide_profiles g JOIN users u ON u.id=g.user_id
                        WHERE g.user_id=%s AND g.verification_status='verified' AND u.status='active'""", (guide_id,)).fetchone()
    if not g: fail(404, "Guide not found")
    g["verification"] = "ID and selfie checked by an administrator"                 # NFR-S3: say what was checked
    g["reviews"] = conn.execute("""SELECT r.rating, r.comment, r.guide_reply, r.created_at, split_part(t.name,' ',1) AS tourist
        FROM reviews r JOIN users t ON t.id=r.tourist_id
        WHERE r.guide_id=%s AND r.status='published' ORDER BY r.created_at DESC LIMIT 20""", (guide_id,)).fetchall()
    return g
