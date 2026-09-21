from collections import defaultdict

from models import CommentCount, DistributionRow, PizzeriaRow, SessionFile, SummaryResponse
from utils import compute_session_status


def build_summary(session: SessionFile) -> SummaryResponse:
    status = compute_session_status(
        session.session_date,
        session.start_time,
        session.end_time,
        session.grace_period_minutes,
        session.closed_at,
    )

    distribution = sorted(
        [
            DistributionRow(
                order_id=o.id,
                member_name=o.member_name,
                client_ip=o.client_ip,
                pizza_name=o.pizza_name,
                price=o.pizza_price,
                created_at=o.created_at,
                comment=o.comment,
                received=o.received,
                menu_name=o.menu_name,
            )
            for o in session.orders
        ],
        key=lambda r: r.member_name.lower(),
    )

    # Keyed on (menu_id, pizza_name) rather than pizza_name alone, so two
    # menus each selling e.g. "Margherita" produce two separate rows instead
    # of merging into one count — each is typically a different pizzeria.
    agg: dict[tuple[str | None, str], dict] = defaultdict(
        lambda: {"menu_name": None, "count": 0, "total": 0.0, "comments": defaultdict(int)}
    )
    for o in session.orders:
        key = (o.menu_id, o.pizza_name)
        agg[key]["menu_name"] = o.menu_name
        agg[key]["count"] += 1
        agg[key]["total"] += o.pizza_price
        if o.comment:
            agg[key]["comments"][o.comment] += 1

    pizzeria = [
        PizzeriaRow(
            menu_id=menu_id,
            menu_name=d["menu_name"],
            pizza_name=pizza_name,
            count=d["count"],
            total_price=round(d["total"], 2),
            comments=[CommentCount(text=t, count=c) for t, c in sorted(d["comments"].items())],
        )
        for (menu_id, pizza_name), d in sorted(agg.items(), key=lambda kv: (kv[0][1], kv[0][0] or ""))
    ]

    return SummaryResponse(
        session_id=session.id,
        status=status,
        distribution=distribution,
        pizzeria=pizzeria,
        total_orders=len(session.orders),
        total_price=round(sum(o.pizza_price for o in session.orders), 2),
    )
