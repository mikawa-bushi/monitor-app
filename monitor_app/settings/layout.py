"""ダッシュボードに何をどの順で出すかを、設定から決める。

``dashboard.cards`` / ``dashboard.kpis`` を読むのはこのモジュールだけで、ページも点検も
ここの結果を使う。大型表示(/kiosk)と ``/api/kpis``・``/api/alerts`` は使わない
(手元の画面を片付けても、壁の大型表示は変わらない)。
"""

from __future__ import annotations

from dataclasses import dataclass

from .declarative import (
    CardWidth,
    DashboardCard,
    DashboardConfig,
    DashboardKpi,
    MonitorConfig,
)


@dataclass(frozen=True)
class LayoutCard:
    """カード 1 枚(ビュー 1 つ)。出していないビューも同じ形で表す。"""

    view: str
    #: 表で出す(グラフの無いビューはいつも表)。
    table: bool
    width: CardWidth
    #: ``cards`` に何も書かなければ出るビューか。
    default: bool


@dataclass(frozen=True)
class DashboardLayout:
    """ダッシュボードの中身。リストはどれも並べる順。"""

    columns: int
    kpis: list[str]
    hidden_kpis: list[str]
    cards: list[LayoutCard]
    #: カードになっていない残りのビューすべて。
    spare_cards: list[LayoutCard]
    #: ``cards`` / ``kpis`` に書いてあるが設定に無い名前(読み飛ばした)。
    unknown_views: list[str]
    unknown_kpis: list[str]

    @property
    def all_hidden(self) -> bool:
        """出すものはあるのに、すべて隠してあるか。"""
        hidden = self.hidden_kpis or any(card.default for card in self.spare_cards)
        return bool(hidden) and not self.kpis and not self.cards


def dashboard_layout(config: MonitorConfig) -> DashboardLayout:
    """設定からダッシュボードの中身を決める。

    ``cards`` / ``kpis`` に書いたものを書いた順に先頭へ並べ、書かなかった既定のもの
    (``dashboard.views``、空ならグラフのある全ビュー。KPI は全部)を後ろに続ける。
    同じ名前を 2 回書いたら先の方を使う。
    """
    dashboard = config.dashboard
    default = dashboard.views or [
        name for name, view in config.views.items() if view.chart is not None
    ]
    entries = {entry.view: entry for entry in reversed(dashboard.cards)}
    cards: list[LayoutCard] = []
    spare_cards: list[LayoutCard] = []
    unknown_views: list[str] = []
    written = [entry.view for entry in dashboard.cards]
    for name in dict.fromkeys([*written, *default, *config.views]):
        view = config.views.get(name)
        if view is None:
            unknown_views.append(name)
            continue
        entry = entries.get(name) or DashboardCard(
            view=name, hidden=name not in default
        )
        card = LayoutCard(
            view=name,
            table=view.chart is None or entry.as_table,
            width=entry.width,
            default=name in default,
        )
        (spare_cards if entry.hidden else cards).append(card)

    hidden = {entry.kpi: entry.hidden for entry in reversed(dashboard.kpis)}
    kpis = list(dict.fromkeys([*(e.kpi for e in dashboard.kpis), *config.kpis]))
    return DashboardLayout(
        columns=dashboard.columns,
        kpis=[n for n in kpis if n in config.kpis and not hidden.get(n)],
        hidden_kpis=[n for n in kpis if n in config.kpis and hidden.get(n)],
        cards=cards,
        spare_cards=spare_cards,
        unknown_views=unknown_views,
        unknown_kpis=[n for n in kpis if n not in config.kpis],
    )


def full_layout(config: MonitorConfig) -> DashboardConfig:
    """今の並びを、すべてのビューと KPI を書いた ``dashboard`` の設定で返す。

    出すものが先、隠すものが後。編集の画面(/?edit=1)は、これを書き換えて保存する。
    """
    layout = dashboard_layout(config)
    cards = [(card, False) for card in layout.cards]
    cards += [(card, True) for card in layout.spare_cards]
    kpis = [(name, False) for name in layout.kpis]
    kpis += [(name, True) for name in layout.hidden_kpis]
    return DashboardConfig(
        views=config.dashboard.views,
        columns=layout.columns,
        cards=[
            DashboardCard(
                view=card.view,
                hidden=hidden,
                as_table=card.table and config.views[card.view].chart is not None,
                width=card.width,
            )
            for card, hidden in cards
        ],
        kpis=[DashboardKpi(kpi=name, hidden=hidden) for name, hidden in kpis],
    )
