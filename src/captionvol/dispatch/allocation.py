"""批量派单的全局排位与分配。

两类朴素顺序都会出事：

* 按报名先后让早报名者先挑，技能全面的人可能拿走某位窄技能志愿者唯一能做的
  小语种急片；
* 反过来只按技能稀缺度顺序派人，又可能让先报名、选择面窄的人整批空等。

这里把整批资格矩阵建成二分图（志愿者—短片），用**最大基数匹配**先保证能被
服务的志愿者都拿到单（任何人都不会在存在可行匹配时空等），再在所有最大匹配中
按字典序最小化分配代价：

1. 先让稀缺片（合格志愿者少）出单；
2. 再让选择面窄（技能稀缺、可选片少）的志愿者优先获得其临界片；
3. 然后尊重报名次序（下标小者优先；在并非所有志愿者都能匹配时决定谁出单）；
4. 最后采用现有复校裁决给出的志愿者个人排位。

短片到汇点容量恒为 1，因此同一短片在一批中至多派给一人；志愿者到源点容量为
``capacity``（默认 1，即每轮每位志愿者至多一张派单，其完整可认领片单仍由
``sheet`` 返回）。

实现只用标准库；规模为志愿者 ≤24、候选边数百以内，逐增广最短路（SPFA）足够。
"""

from collections import deque
from dataclasses import dataclass

#: 边代价的四个字典序分量：(片稀缺排位, 志愿者可选片数, 报名下标, 个人排位)。
Cost = tuple[int, int, int, int]
ZERO_COST: Cost = (0, 0, 0, 0)


def cost_add(left: Cost, right: Cost) -> Cost:
    return tuple(a + b for a, b in zip(left, right, strict=True))


def cost_neg(value: Cost) -> Cost:
    return tuple(-part for part in value)


@dataclass(frozen=True)
class Candidate:
    """某位志愿者片单中的一条候选（已通过既有召回与业务裁决）。"""

    key: str
    revision: int
    rank: int
    score: float = 0.0


@dataclass
class Allocation:
    """分配结果。

    ``owner`` 为 ``短片 key -> 志愿者下标``；``films_of`` 为
    ``志愿者下标 -> 已派短片 key``（按策略出单顺序）；``basis`` 记录每条配对
    的仲裁依据，供协调员对账。
    """

    owner: dict[str, int]
    films_of: dict[int, list[str]]
    basis: dict[tuple[int, str], str]
    flow: int
    film_degree: dict[str, int]
    volunteer_options: dict[int, int]
    scarcity_rank: dict[str, int]

    def pair_for(self, volunteer_index: int) -> str | None:
        films = self.films_of.get(volunteer_index) or ()
        return films[0] if films else None


def match_edges(volunteer_count, film_keys, edges, capacity=1):
    """对原始资格边执行字典序最小代价最大匹配。

    :param volunteer_count: 志愿者数量（下标 0..n-1，下标即报名次序）。
    :param film_keys: 本批出现过的全部短片 key（顺序不影响结果确定性）。
    :param edges: 可迭代的 ``(volunteer_index, film_key, personal_rank)``。
    :param capacity: 每位志愿者每批最多承接的派单数。
    :returns: :class:`Allocation`
    """
    films = tuple(dict.fromkeys(film_keys))
    film_index = {key: i for i, key in enumerate(films)}
    degree = {key: 0 for key in films}
    options = {vi: 0 for vi in range(volunteer_count)}
    normalized_edges = []
    for volunteer, film, rank in edges:
        if film not in film_index:
            raise ValueError(f'unknown film in edge: {film!r}')
        if not 0 <= volunteer < volunteer_count:
            raise ValueError(f'volunteer index out of range: {volunteer}')
        degree[film] += 1
        options[volunteer] += 1
        normalized_edges.append((volunteer, film, int(rank)))

    # 稀缺排位：合格志愿者越少越稀缺；同度按 key 稳定排序。
    scarcity_rank = {key: rank for rank, (key, _) in enumerate(
        sorted(degree.items(), key=lambda item: (item[1], item[0])))}

    V = volunteer_count
    F = len(films)
    source = 0
    volunteer_base = 1
    film_base = 1 + V
    sink = film_base + F
    node_count = sink + 1
    graph: list[list[list]] = [[] for _ in range(node_count)]

    def add_edge(u, v, cap, cost, tag):
        forward = [v, cap, cost, len(graph[v]), tag]
        # 残余反向边承载负代价：增广改派时才能正确抵消已选配对的字典序代价。
        backward = [u, 0, cost_neg(cost), len(graph[u]), None]
        graph[u].append(forward)
        graph[v].append(backward)
        return forward

    for vi in range(V):
        add_edge(source, volunteer_base + vi, capacity, ZERO_COST, ('source', vi))
    for fi, key in enumerate(films):
        add_edge(film_base + fi, sink, 1, ZERO_COST, ('sink', key))

    vf_edges = []
    # 固定加边顺序：代价字典序相同的残余路径竞争也由此确定，保证可复现。
    ordered = sorted(
        normalized_edges,
        key=lambda edge: (scarcity_rank[edge[1]], options[edge[0]], edge[0], edge[2], edge[1]),
    )
    for vi, key, rank in ordered:
        fi = film_index[key]
        cost = (scarcity_rank[key], options[vi], vi, rank)
        forward = add_edge(volunteer_base + vi, film_base + fi, 1, cost, ('assignment', vi, key))
        vf_edges.append((forward, vi, key))

    flow = 0
    while True:
        dist: list[Cost | None] = [None] * node_count
        previous_node = [-1] * node_count
        previous_edge = [-1] * node_count
        queued = [False] * node_count
        dist[source] = ZERO_COST
        queue = deque([source])
        queued[source] = True
        while queue:
            u = queue.popleft()
            queued[u] = False
            for edge_index, edge in enumerate(graph[u]):
                to, cap, edge_cost, _reverse_index, _tag = edge
                if cap <= 0 or dist[u] is None:
                    continue
                candidate = cost_add(dist[u], edge_cost)
                if dist[to] is None or candidate < dist[to]:
                    dist[to] = candidate
                    previous_node[to] = u
                    previous_edge[to] = edge_index
                    if not queued[to]:
                        queue.append(to)
                        queued[to] = True
        if dist[sink] is None:
            break
        # 所有容量为 1 的分配边决定增广瓶颈恒为 1。
        node = sink
        while node != source:
            parent = previous_node[node]
            edge_index = previous_edge[node]
            edge = graph[parent][edge_index]
            edge[1] -= 1
            reverse_index = edge[3]
            graph[node][reverse_index][1] += 1
            node = parent
        flow += 1

    owner: dict[str, int] = {}
    films_of: dict[int, list[str]] = {vi: [] for vi in range(V)}
    for forward, vi, key in vf_edges:
        if forward[1] == 0:  # 正向容量已耗尽 => 该配对在最终匹配中
            owner[key] = vi
            films_of[vi].append(key)

    basis: dict[tuple[int, str], str] = {}
    for key, vi in owner.items():
        if degree[key] == 1:
            reason = 'ONLY_ELIGIBLE_VOLUNTEER'
        elif options[vi] == 1:
            reason = 'VOLUNTEER_ONLY_OPTION'
        else:
            reason = 'MAX_COVERAGE_MATCH'
        basis[(vi, key)] = reason

    return Allocation(owner=owner, films_of=films_of, basis=basis, flow=flow,
                      film_degree=dict(degree), volunteer_options=dict(options),
                      scarcity_rank=scarcity_rank)


def allocate_sheets(sheets, capacity=1):
    """从每位志愿者的候选片单构造资格矩阵并分配。

    ``sheets`` 为有序序列，每项需有 ``vid`` 与 ``candidates``
    （:class:`Candidate` 序列，``rank`` 为该志愿者片单内的 1 基排位）。
    序列顺序即报名次序。
    """
    volunteer_count = len(sheets)
    film_keys = []
    edges = []
    for vi, sheet in enumerate(sheets):
        seen = set()
        for candidate in sheet.candidates:
            if candidate.key not in seen:
                seen.add(candidate.key)
                if candidate.key not in film_keys:
                    film_keys.append(candidate.key)
                edges.append((vi, candidate.key, candidate.rank))
    return match_edges(volunteer_count, film_keys, edges, capacity=capacity)
