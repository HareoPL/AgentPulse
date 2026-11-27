"""Czysta logika domenowa wykrywania cykli w grafie zależności zadań DAG (AGP-174)."""
from __future__ import annotations


def detect_task_cycles(adj: dict[str, list[str]]) -> set[str]:
    """Wykrywa cykle w grafie zależności za pomocą algorytmu DFS (3-kolorowanie).

    Zwraca zbiór ticketów, które biorą udział w cyklu lub od niego zależą.
    """
    state: dict[str, int] = {}  # 0: UNVISITED, 1: VISITING, 2: VISITED
    nodes_with_cycles: set[str] = set()

    def dfs(node: str) -> bool:
        state[node] = 1
        has_cycle = False
        for dep in adj.get(node, []):
            dep_state = state.get(dep, 0)
            if dep_state == 1 or dep in nodes_with_cycles:
                # Krawędź wsteczna lub przejście do węzła uczestniczącego w cyklu
                has_cycle = True
            elif dep_state == 0:
                has_cycle = dfs(dep) or has_cycle
        state[node] = 2
        if has_cycle:
            nodes_with_cycles.add(node)
        return has_cycle

    for ticket in list(adj.keys()):
        if state.get(ticket, 0) == 0:
            dfs(ticket)

    return nodes_with_cycles
