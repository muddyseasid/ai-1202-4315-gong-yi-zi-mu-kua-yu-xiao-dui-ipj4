"""批量派单（M8）：复用批量复校召回，在同一发布版上为多位志愿者做稀缺公平分配。"""

from .allocation import Allocation, Candidate, allocate_sheets, match_edges
from .contracts import DispatchRequest, VolunteerRequest, parse_dispatch
from .service import dispatch_batch, plan_dispatch

__all__ = [
    'Allocation',
    'Candidate',
    'DispatchRequest',
    'VolunteerRequest',
    'allocate_sheets',
    'dispatch_batch',
    'match_edges',
    'parse_dispatch',
    'plan_dispatch',
]
