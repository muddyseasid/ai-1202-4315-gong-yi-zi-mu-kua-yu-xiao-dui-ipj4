"""批量派单服务。

一次派单批次在单个只读事务内完成：

1. 钉住当前发布版号（``versions.head``）与开批时刻的信号折叠视图；
2. 一次性算出开批前已认领 / 已停校的短片，作为整批排除闸门；
3. 每位志愿者沿用 ``find-cues`` 的同一套 查询理解 → 多路召回 → 业务裁决 →
   排位渲染 流水线，所有阶段都校验同一版号与指纹；
4. 把各人的可认领片单汇入全局稀缺匹配，输出排他派单与每人片单。

片单切换（发布）后再回滚时，新批次读到的是回滚后的当前版号；批次内召回与
排位只使用这一个版快照，不会跨版混单。
"""

from dataclasses import dataclass

from ..credit_reviews.fold import fold
from ..domain import MARKET
from ..language_bridge import service as language
from ..language_clearance import service as review
from ..cue_search import service as finder
from ..primitives import Principal, Problem, RequestFrame
from ..revision_claim.present import render
from ..translation_versions import service as versions
from .allocation import allocate_sheets
from .contracts import DispatchRequest, parse_dispatch
from .present import build_response, sheet_rows


@dataclass(frozen=True)
class PreparedSheet:
    index: int
    vol: object
    rows: tuple
    candidates: tuple
    metrics: dict
    filters: dict
    query_view: dict


def open_view(connection, edition, at):
    """开批时刻的信号视图（严格 as-of，不把开批之后的停校/授权变动计入）。"""
    return fold(connection, edition, at, at)


def find_batch_exclusions(edition, view, at):
    """开批前已被认领或停校的短片：整批排除，且只计算一次。"""
    excluded = {}
    for key, row in edition.rows.items():
        signal = view.states.get(key)
        if signal is None:
            continue
        if signal.blocked:
            excluded[key] = {
                'key': key, 'revision': row['revision'], 'at': at,
                'reason': 'STOPPED_BEFORE_OPEN', 'code': 'CUE_REVIEW_STOPPED',
            }
            continue
        active_claims = [
            claim for claim in signal.reservations
            if claim.get('opens', 0) <= at < claim.get('closes', 0)
        ]
        if active_claims:
            claim = max(active_claims, key=lambda item: (item.get('closes', 0), item.get('request', '')))
            excluded[key] = {
                'key': key, 'revision': row['revision'], 'at': at,
                'reason': 'ALREADY_CLAIMED_BEFORE_OPEN', 'code': 'CUE_REVIEW_ALREADY_CLAIMED',
                'claim_request': claim.get('request'),
                'opens': claim.get('opens'), 'closes': claim.get('closes'),
            }
    return excluded


def _prepare_volunteer(edition, view, vol, excluded_keys):
    actor = Principal(vol.vid, vol.role, MARKET)
    frame = RequestFrame.read(vol.message, actor)
    terms = language.prepare(frame, edition)
    retrieval = finder.retrieve(terms, edition, frame, view)
    decided = review.decide(retrieval, view, frame, terms)
    receipt = render(frame, terms, retrieval, decided)
    # 片单排位沿用业务裁决次序（-value, key），并在整批排除闸门后重排为 1 基名次。
    rows, candidates = sheet_rows(decided.allowed, excluded_keys)
    return PreparedSheet(
        index=vol.index, vol=vol, rows=rows, candidates=candidates,
        metrics=dict(receipt.response['metrics']),
        filters=dict(receipt.response['filters']),
        query_view=dict(receipt.response['query']),
    )


def dispatch_batch(connection, packet, coordinator=None):
    request = packet if isinstance(packet, DispatchRequest) else parse_dispatch(packet)

    # 整批唯一版快照：后续每个阶段都拿同一个 edition 对象，版号/指纹不一致会
    # 由既有 RETRIEVAL_VERSION_CHANGED / POLICY_VERSION_CHANGED 守卫拒绝。
    edition = versions.head(connection)
    if edition.number < 1:
        raise Problem('EDITION_NOT_PUBLISHED', 'edition', 409)

    view = open_view(connection, edition, request.at)
    excluded = find_batch_exclusions(edition, view, request.at)
    excluded_keys = frozenset(excluded)

    prepared = [_prepare_volunteer(edition, view, vol, excluded_keys)
                for vol in request.volunteers]

    allocation = allocate_sheets(prepared, capacity=request.capacity)
    return build_response(request, edition, view, prepared, allocation, excluded, coordinator)


#: 语义别名：派单规划（召回 + 排位 + 分配）的入口。
plan_dispatch = dispatch_batch
