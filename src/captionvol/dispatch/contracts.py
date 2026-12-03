"""批量派单契约：派单批次请求的校验与不可变数据结构。

派单批次复用 ``find-cues`` 的查询契约：每位志愿者就是一条带身份与报名次序的
复校查询，``facts.available`` 即其技能栈。批次在开批时刻钉住一个发布版号与
一份信号折叠视图，所有志愿者的召回、裁决与排位都来自同一版。
"""

from dataclasses import dataclass

from ..primitives import Problem, integer, key, moment, record, text, vector, words


#: 经过验证的分配策略。默认 ``balanced`` 先保证最大覆盖，再按稀缺度与报名次序仲裁。
POLICY_ALIASES = {
    'balanced': 'balanced',
    'fair': 'balanced',
    'scarcity-fair': 'balanced',
    'scarcity_fair': 'balanced',
    'coverage': 'balanced',
}

#: 志愿者条目里属于派单元数据、不进入 find-cues 帧的字段。
META_FIELDS = frozenset({
    'id', 'vid', 'volunteer_id', 'name', 'joined_at', 'registered_at',
    'order', 'role', 'skills',
})

MAX_VOLUNTEERS = 24
MAX_CAPACITY = 20


@dataclass(frozen=True)
class VolunteerRequest:
    """一位志愿者的派单输入。

    ``index`` 是其在批次数组中的位置（从 0 开始），即报名先后次序：数组顺序
    就是报名顺序，早报名者下标更小。``message`` 是规范化后的 find-cues 请求。
    """

    vid: str
    name: str | None
    index: int
    joined_at: int | None
    role: str
    request: str
    skills: tuple[str, ...]
    message: dict


@dataclass(frozen=True)
class DispatchRequest:
    batch: str
    at: int
    policy: str
    capacity: int
    volunteers: tuple[VolunteerRequest, ...]


def parse_dispatch(raw):
    """校验并规范化派单包，返回 :class:`DispatchRequest`。

    兼容两种外层写法：``{"volunteers":[...]}`` 与沿用批量复校接口的
    ``{"queries":[...]}``。志愿者条目可直接带 ``skills`` 简写，也可把技能放在
    既有 ``facts.available`` 中；两处同时给出时必须一致。

    开批时刻 ``at`` 的解析顺序：包级 ``at`` → 第一条志愿者查询自带的 ``at``
    （与仓库内固定台账的测试约定一致）→ 当前时间。解析后所有帧统一到该时刻，
    保证整批只有一个时间面。
    """
    document = record(raw, 'dispatch')

    entries = document.get('volunteers', document.get('queries'))
    entries = vector(entries, 'volunteers', MAX_VOLUNTEERS)
    if not entries:
        raise Problem('DISPATCH_NO_VOLUNTEERS', 'volunteers')

    if document.get('at') is not None:
        opened_at = moment(document['at'])
    else:
        inherited = next((entry.get('at') for entry in entries
                          if isinstance(entry, dict) and entry.get('at') is not None), None)
        opened_at = moment(inherited)

    batch_value = document.get('batch', document.get('request'))
    batch = key(batch_value, 'batch') if batch_value is not None else f'dispatch-{opened_at}'

    policy_value = document.get('policy', 'balanced')
    policy = text(policy_value, 'policy', 40)
    if policy not in POLICY_ALIASES:
        raise Problem('UNKNOWN_DISPATCH_POLICY', 'policy')
    policy = POLICY_ALIASES[policy]

    capacity = integer(document.get('capacity', 1), 'capacity', 1, MAX_CAPACITY)

    volunteers = []
    for index, raw_entry in enumerate(entries):
        field = f'volunteers[{index}]'
        entry = record(raw_entry, field)

        request_value = entry.get('request') or f'{batch}-v{index + 1}'
        request_id = key(request_value, f'{field}.request')

        vid_value = entry.get('id') or entry.get('vid') or entry.get('volunteer_id') or request_id
        vid = key(vid_value, f'{field}.id')

        name = None
        if entry.get('name') is not None:
            name = text(entry['name'], f'{field}.name', 80)

        joined_value = entry.get('joined_at', entry.get('registered_at'))
        joined_at = integer(joined_value, f'{field}.joined_at') if joined_value is not None else None

        role = entry.get('role', 'reviewer')
        if type(role) is not str or role not in ('reader', 'reviewer', 'operator'):
            raise Problem('UNKNOWN_AUDIENCE', f'{field}.role')

        message = {k: v for k, v in entry.items() if k not in META_FIELDS}
        # 整批共用开批时刻：任何志愿者条目的独立 at 都不能让批次出现两个时间面。
        message['at'] = opened_at
        message['request'] = request_id

        skills = entry.get('skills')
        if skills is not None:
            skill_tuple = words(skills, f'{field}.skills', 12)
            facts = dict(message.get('facts') or {})
            existing = facts.get('available')
            if existing is not None and tuple(existing) != skill_tuple:
                raise Problem('DISPATCH_SKILLS_CONFLICT', f'{field}.skills')
            facts['available'] = list(skill_tuple)
            message['facts'] = facts
        skills_tuple = tuple((message.get('facts') or {}).get('available') or ())

        volunteers.append(VolunteerRequest(
            vid=vid, name=name, index=index, joined_at=joined_at, role=role,
            request=request_id, skills=skills_tuple, message=message,
        ))

    return DispatchRequest(batch=batch, at=opened_at, policy=policy,
                           capacity=capacity, volunteers=tuple(volunteers))
