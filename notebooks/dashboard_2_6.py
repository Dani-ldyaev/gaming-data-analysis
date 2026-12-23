"""Interactive views of the Steam catalogue and the independent tests from 2.4."""

from html import escape

import ipywidgets as widgets
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots


INK = "#172A43"
MUTED = "#52677D"
TEAL = "#087F83"
BLUE = "#4267C5"
GOLD = "#B77918"
SLATE = "#8DA1B5"
GRID = "#E4EAF1"
PALE = "#F2F6FB"
WHITE = "#FFFFFF"
COHORTS = ["До 2020", "2020–2024", "2025", "2026+", "Неизвестно"]
PRICES = ["Бесплатная", "0–5 $", "5–15 $", "15–30 $", "30+ $"]
LANGUAGES = ["1", "2–3", "4–10", "11+"]
MODEL_COLORS = {
    "CatBoost": TEAL, "Random Forest": BLUE, "Random Forest residual": "#8054A8",
    "Logistic Regression": GOLD, "Ridge": GOLD, "Previous 3 months": SLATE,
    "Last month": "#6E8497", "Dummy": SLATE,
}
MODEL_LABELS = {
    "Logistic Regression": "Лог. регрессия", "Dummy": "Базовая модель",
    "Dummy median": "Медиана", "Dummy mean": "Среднее",
    "Previous 3 months": "Пред. 3 месяца", "Last month": "Последний месяц",
    "Random Forest residual": "RF с остатком", "Early rate × 2": "Темп первых 30 дней × 2",
}
SOURCES = {"RAWG": "rawg_id", "Twitch": "twitch_hours_watched",
           "YouTube": "youtube_video_count", "Wikidata": "wikidata_uri",
           "Steam · игроки": "avg_players_12m"}


def number(value, decimals=0):
    if pd.isna(value):
        return "—"
    return f"{value:,.{decimals}f}".replace(",", " ").replace(".", ",")


def percent(value):
    return f"{number(100 * value, 1)}%" if pd.notna(value) else "—"


def model_label(name):
    return MODEL_LABELS.get(name, name)


def prepare_profile(profile):
    required = {"steam_app_id", "name", "release_year", "primary_genre", "price",
                "catalog_age_days", "review_count", "positive_share", "recommendations",
                "supported_language_count", "has_coop", "has_multiplayer", "has_single_player",
                *SOURCES.values()}
    missing = required - set(profile)
    if missing:
        raise ValueError(f"В профиле 2.4 отсутствуют поля: {sorted(missing)}")
    if profile.steam_app_id.duplicated().any():
        raise ValueError("Профиль должен содержать одну строку на AppID")
    result = profile.copy()
    result["primary_genre"] = result.primary_genre.fillna("Не указан")
    result["cohort"] = pd.cut(result.release_year, [-np.inf, 2019, 2024, 2025, np.inf],
                              labels=COHORTS[:-1]).astype("string").fillna(COHORTS[-1])
    result["price_band"] = pd.cut(result.price, [-0.01, 0, 5, 15, 30, np.inf],
                                  labels=PRICES).astype("string")
    result["language_band"] = pd.cut(result.supported_language_count, [0, 1, 3, 10, np.inf],
                                     labels=LANGUAGES).astype("string")
    result["high_interest"] = result.review_count.ge(100).fillna(False)
    return result


def cohort_sample(profile):
    return profile.loc[profile.catalog_age_days.ge(365) & profile.review_count.ge(0)].copy()


def filter_games(games, genre="Все", cohort="Все", price="Все"):
    mask = pd.Series(True, index=games.index)
    for column, value in [("primary_genre", genre), ("cohort", cohort), ("price_band", price)]:
        if value != "Все":
            mask &= games[column].eq(value).fillna(False)
    return games.loc[mask]


def group_rates(data, column, order=None):
    grouped = data.groupby(column, observed=True)["high_interest"].agg(n="size", hits="sum")
    grouped = grouped.loc[grouped.n.ge(30)].copy()
    if order is not None:
        grouped = grouped.reindex([key for key in order if key in grouped.index])
    p = grouped.hits.astype(float) / grouped.n
    z = 1.959964
    denominator = 1 + z**2 / grouped.n
    center = (p + z**2 / (2 * grouped.n)) / denominator
    radius = z * np.sqrt(p * (1 - p) / grouped.n + z**2 / (4 * grouped.n**2)) / denominator
    grouped["rate"] = p
    grouped["lower"] = (center - radius).clip(0, 1)
    grouped["upper"] = (center + radius).clip(0, 1)
    return grouped


def chart_layout(fig, height=610):
    fig.update_layout(
        template="plotly_white", autosize=True, height=height,
        paper_bgcolor=WHITE, plot_bgcolor=WHITE, font=dict(family="Segoe UI, Arial, sans-serif", size=13, color=INK),
        margin=dict(l=78, r=38, t=54, b=58), hoverlabel=dict(bgcolor=INK, font_color=WHITE),
        legend=dict(orientation="h", yanchor="bottom", y=-0.13, x=0, font=dict(size=12)),
        hovermode="closest", showlegend=False,
    )
    fig.update_xaxes(showgrid=False, zeroline=False, tickfont=dict(color=MUTED, size=12),
                     title_font=dict(size=12, color=MUTED), automargin=True)
    fig.update_yaxes(gridcolor=GRID, zeroline=False, tickfont=dict(color=MUTED, size=12),
                     title_font=dict(size=12, color=MUTED), automargin=True)
    for annotation in fig.layout.annotations:
        if annotation.xref == "paper" and annotation.yref == "paper":
            axis = min(fig.select_xaxes(), key=lambda x: abs(sum(x.domain)/2 - annotation.x))
            annotation.update(x=axis.domain[0], xanchor="left", font=dict(size=15, color=INK))
    return fig


def grid(titles, rows, cols=2, **kwargs):
    return make_subplots(rows=rows, cols=cols, subplot_titles=titles,
                         horizontal_spacing=.18, vertical_spacing=.11, **kwargs)


def empty_subplot(fig, row, col, message="Нет групп с 30 играми"):
    index = (row - 1) * 2 + col
    suffix = str(index) if index > 1 else ""
    fig.add_annotation(text=message, x=.5, y=.5, xref=f"x{suffix} domain", yref=f"y{suffix} domain",
                       showarrow=False, font=dict(size=13, color=MUTED))


def rate_bars(fig, data, row, col, baseline, horizontal=False):
    if data.empty:
        empty_subplot(fig, row, col)
        return
    groups = [str(x) for x in data.index]
    rate = data.rate.to_numpy(dtype=float)
    details = np.column_stack([data.n, data.hits, data.lower, data.upper]).astype(float)
    error = dict(type="data", symmetric=False, array=data.upper - data.rate,
                 arrayminus=data.rate - data.lower, color=MUTED, thickness=1, width=3)
    fields = dict(x=rate, y=groups, orientation="h", error_x=error) if horizontal else dict(
        x=groups, y=rate, error_y=error)
    fig.add_trace(go.Bar(**fields, marker_color=[TEAL if p >= baseline else SLATE for p in rate],
                         customdata=details, text=[percent(p) for p in rate], textposition="outside",
                         textfont=dict(size=11), cliponaxis=False,
                         hovertemplate="%{customdata[1]:,.0f} из %{customdata[0]:,.0f} игр<br>"
                                       "Доля: %{text}<br>95% ДИ: %{customdata[2]:.1%} – %{customdata[3]:.1%}<extra>%{y}</extra>"
                         if horizontal else "%{x}<br>%{customdata[1]:,.0f} из %{customdata[0]:,.0f} игр<br>"
                                             "Доля: %{text}<br>95% ДИ: %{customdata[2]:.1%} – %{customdata[3]:.1%}<extra></extra>"),
                  row=row, col=col)
    axis = fig.update_xaxes if horizontal else fig.update_yaxes
    axis(tickformat=".0%", range=[0, min(1.13, max(.1, baseline, data.upper.max()) * 1.24)], row=row, col=col)
    if horizontal:
        fig.add_vline(x=baseline, line_dash="dot", line_color=GOLD, row=row, col=col)
        fig.update_yaxes(categoryorder="array", categoryarray=groups, row=row, col=col)
    else:
        fig.add_hline(y=baseline, line_dash="dot", line_color=GOLD, row=row, col=col)
        fig.update_xaxes(categoryorder="array", categoryarray=groups, row=row, col=col)


def overview_figure(data):
    fig = grid(["Основные жанры", "Цена игры", "Локализация", "Игровые режимы",
                "Период выпуска", "Распределение числа оценок"], rows=3)
    if data.empty:
        for row in range(1, 4):
            for col in range(1, 3):
                empty_subplot(fig, row, col, "Нет игр по выбранным фильтрам")
        return chart_layout(fig, 950)
    baseline = data.high_interest.mean()
    genres = group_rates(data, "primary_genre").nlargest(8, "n").sort_values("rate")
    rate_bars(fig, genres, 1, 1, baseline, horizontal=True)
    rate_bars(fig, group_rates(data, "price_band", PRICES), 1, 2, baseline)
    rate_bars(fig, group_rates(data, "language_band", LANGUAGES), 2, 1, baseline)

    mode_upper = [baseline]
    for name, short, column in [("Кооператив", "Кооп.", "has_coop"), ("Мультиплеер", "Мульти.", "has_multiplayer"),
                                ("Одиночная игра", "Соло", "has_single_player")]:
        summary = group_rates(data, column, [False, True])
        if summary.empty:
            continue
        mode_upper.append(summary.upper.max())
        fig.add_trace(go.Bar(x=[f"{short}<br>{'есть' if value else 'нет'}" for value in summary.index], y=summary.rate,
                             name=name, marker_color=[TEAL if p >= baseline else SLATE for p in summary.rate], text=[percent(p) for p in summary.rate],
                             textposition="outside", textfont=dict(size=10), cliponaxis=False,
                             customdata=np.column_stack([summary.n, summary.hits, summary.lower, summary.upper]).astype(float),
                             error_y=dict(type="data", symmetric=False, array=summary.upper-summary.rate,
                                          arrayminus=summary.rate-summary.lower, color=MUTED, thickness=1, width=2),
                             hovertemplate=name+" · %{x}<br>%{customdata[1]:,.0f} из %{customdata[0]:,.0f} игр<br>"
                                           "%{y:.1%}<br>95% ДИ: %{customdata[2]:.1%} – %{customdata[3]:.1%}<extra></extra>"), row=2, col=2)
    if not any(t.xaxis == "x4" for t in fig.data):
        empty_subplot(fig, 2, 2)
    fig.add_hline(y=baseline, line_dash="dot", line_color=GOLD, row=2, col=2)
    fig.update_yaxes(tickformat=".0%", range=[0, min(1.13, max(.1, *mode_upper) * 1.24)], row=2, col=2)
    rate_bars(fig, group_rates(data, "cohort", COHORTS), 3, 1, baseline)

    # Keep the five interest charts on one percentage scale within the selected slice.
    upper_bounds = [baseline, .1]
    for trace in fig.data:
        horizontal = trace.orientation == "h"
        error = trace.error_x if horizontal else trace.error_y
        values = np.asarray(trace.x if horizontal else trace.y, dtype=float)
        upper_bounds.append(float(np.max(values + np.asarray(error.array, dtype=float))))
    shared_max = min(1.13, np.ceil(max(upper_bounds) * 1.16 * 10) / 10)
    fig.update_xaxes(range=[0, shared_max], tickformat=".0%", row=1, col=1)
    for row, col in [(1, 2), (2, 1), (2, 2), (3, 1)]:
        fig.update_yaxes(range=[0, shared_max], tickformat=".0%", row=row, col=col)

    bands = ["0", "1–9", "10–99", "100–999", "1000+"]
    counts = pd.cut(data.review_count, [-1, 0, 9, 99, 999, np.inf], labels=bands).value_counts(sort=False)
    shares = counts / len(data)
    fig.add_trace(go.Bar(x=bands, y=shares, customdata=counts, marker_color=[SLATE]*3+[TEAL]*2,
                         text=[percent(p) for p in shares], textposition="outside", textfont=dict(size=11),
                         cliponaxis=False, hovertemplate="%{x} оценок<br>%{customdata:,.0f} игр · %{y:.1%}<extra></extra>"), row=3, col=2)
    fig.update_yaxes(tickformat=".0%", range=[0, min(1.13, shares.max()*1.25)], row=3, col=2)
    fig.update_layout(barmode="group", bargap=.25)
    return chart_layout(fig, 950)


def card_grid(items):
    blocks = []
    for label, value, detail in items:
        blocks.append(f'<div style="background:{WHITE};border:1px solid {GRID};border-radius:11px;padding:14px 16px;min-width:0">'
                      f'<div style="color:{MUTED};font-size:12px;font-weight:600">{escape(label)}</div>'
                      f'<div style="font-size:27px;font-weight:700;color:{INK};margin:6px 0 3px">{escape(value)}</div>'
                      f'<div style="color:{MUTED};font-size:12px;line-height:1.4">{escape(detail)}</div></div>')
    return '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin:9px 0">' + ''.join(blocks) + '</div>'


def panel(title, body, accent=TEAL):
    return (f'<div style="border-left:4px solid {accent};background:{PALE};border-radius:6px;padding:12px 16px;'
            f'color:{INK};font:13px/1.6 Segoe UI,Arial;margin:8px 0">'
            f'<strong style="font-size:14px">{escape(title)}</strong><br>{body}</div>')


def overview_cards(data):
    if data.empty:
        return card_grid([("Игры", "0", "Измени параметры фильтра")])
    measured = data.review_count.gt(0)
    satisfaction = data.loc[measured, "positive_share"].dropna()
    return card_grid([
        ("Игры в срезе", number(len(data)), "Каталог Steam · возраст ≥ 365 дней"),
        ("Востребованные", percent(data.high_interest.mean()), f"{number(data.high_interest.sum())} игр с ≥100 оценками"),
        ("Медиана оценок", number(data.review_count.median(), 1), "Включая игры с нулём оценок"),
        ("Медиана положительных", percent(satisfaction.median()), f"Среди {number(len(satisfaction))} игр с оценками"),
    ])


def overview_notes(data):
    if data.empty:
        return panel("Выборка пуста", "Сбрось один или несколько фильтров."), ""
    missing_languages = data.supported_language_count.isna().sum()
    missing_modes = data.has_coop.isna().sum()
    baseline = data.high_interest.mean()
    clauses = []
    for column, label, order in [("price_band", "Цена", PRICES), ("language_band", "Локализация", LANGUAGES)]:
        summary = group_rates(data, column, order).query("n >= 100")
        if len(summary) >= 2:
            high, low = summary.rate.idxmax(), summary.rate.idxmin()
            if high != low:
                clauses.append(f"{label}: {escape(str(high))} — {percent(summary.loc[high, 'rate'])}, "
                               f"{escape(str(low))} — {percent(summary.loc[low, 'rate'])}.")
    for column, name in [("has_coop", "Кооператив"), ("has_multiplayer", "Мультиплеер")]:
        groups = group_rates(data, column, [False, True]).query("n >= 100")
        if len(groups) == 2:
            clauses.append(f"{name}: {percent(groups.loc[True, 'rate'])} с режимом и {percent(groups.loc[False, 'rate'])} без него.")
    if not clauses:
        clauses.append("В выбранном срезе недостаточно крупных групп для устойчивого сопоставления характеристик.")
    return (panel("Что проверить в продукте", " ".join(clauses) + " Используй эти различия как гипотезы для выбора цены, объёма локализации и режимов с учётом затрат и игр сопоставимого возраста."),
            panel("Как читать диаграммы", f"Пунктир — {percent(baseline)}, доля востребованных игр во всём выбранном срезе. "
                    f"Бирюзовый выделяет группы с долей на уровне пунктира или выше, интервалы — 95% Wilson. Группы с n &lt; 30 скрыты; "
                    f"в локализации отсутствуют данные у {number(missing_languages)} игр, в режимах — у {number(missing_modes)}. "
                    "Основной жанр — первый жанр каталога. Ценовые интервалы включают верхнюю границу, бесплатные игры выделены отдельно. "
                    "Доли востребованных сопоставимы по общей шкале. Возраст и покрытие источника влияют на результат.", SLATE))


def classification_figure(final, curves, summary, importance):
    cl = final.query("target == 'high_interest'").set_index("model")
    fig = grid(["ROC-кривая", "Precision–Recall", "Устойчивость ROC-AUC", "Вклад групп характеристик"], rows=2)
    for model in ["CatBoost", "Random Forest", "Logistic Regression", "Dummy"]:
        for kind, x, y, col, metric in [("ROC", "fpr", "tpr", 1, "test_roc_auc"),
                                           ("PR", "recall", "precision", 2, "test_average_precision")]:
            curve = curves[(curves.model == model) & (curves.curve == kind)].dropna(subset=[x, y])
            # Keep ordered endpoints and a visual sample of the actual curve. Metrics use all points.
            if len(curve) > 1600:
                curve = curve.iloc[np.unique(np.linspace(0, len(curve)-1, 1600).astype(int))]
            fig.add_trace(go.Scatter(x=curve[x], y=curve[y], mode="lines", name=f"{model_label(model)} · {cl.loc[model, metric]:.3f}",
                                     line=dict(color=MODEL_COLORS[model], width=2.5 if model == "CatBoost" else 1.7,
                                               dash="dash" if model == "Dummy" else "solid", shape="hv" if kind == "PR" else "linear"),
                                     hovertemplate=f"{model_label(model)}<br>%{{x:.3f}} · %{{y:.3f}}<extra></extra>",
                                     showlegend=False), row=1, col=col)
    for model in ["CatBoost", "Random Forest", "Logistic Regression"]:
        subset = summary[summary.model.eq(model)].sort_values("test_size")
        x = ["80/20" if p == .2 else "70/30" for p in subset.test_size]
        for part, symbol, dash in [("train", "circle-open", "dot"), ("test", "circle", "solid")]:
            fig.add_trace(go.Scatter(x=x, y=subset[f"{part}_roc_auc_mean"], mode="lines+markers",
                                     name=model_label(model), marker=dict(symbol=symbol, size=8, color=MODEL_COLORS[model]),
                                     line=dict(color=MODEL_COLORS[model], dash=dash),
                                     error_y=dict(type="data", array=subset[f"{part}_roc_auc_sd"], width=3, thickness=1),
                                     hovertemplate=f"{model_label(model)} · {'обучение' if part == 'train' else 'контроль'}<br>%{{x}} · %{{y:.4f}}<extra></extra>",
                                     showlegend=False), row=2, col=1)
    imp = importance.sort_values("auc_decrease_mean")
    fig.add_trace(go.Bar(x=imp.auc_decrease_mean, y=imp.group, orientation="h", marker_color=[SLATE if g == "возраст" else TEAL for g in imp.group],
                         error_x=dict(type="data", array=imp.auc_decrease_sd, width=3, thickness=1),
                         hovertemplate="%{y}<br>Снижение ROC-AUC: %{x:.4f}<extra></extra>"), row=2, col=2)
    for col, x_title, y_title in [(1, "FPR · ложноположительные", "TPR · полнота"), (2, "Recall · полнота", "Precision · точность")]:
        fig.update_xaxes(range=[0, 1], title=x_title, row=1, col=col)
        fig.update_yaxes(range=[0, 1.02], title=y_title, row=1, col=col)
    fig.update_yaxes(title="ROC-AUC", row=2, col=1)
    fig.update_xaxes(title="Снижение ROC-AUC при перемешивании", row=2, col=2)
    return chart_layout(fig, 700)


def metric_table(frame, columns):
    head = ''.join(f'<th style="padding:9px 10px;text-align:{"left" if i == 0 else "right"};color:{WHITE};font-weight:600">{escape(label)}</th>'
                   for i, (_, label, _) in enumerate(columns))
    rows = []
    for idx, (_, row) in enumerate(frame.iterrows()):
        cells = []
        for i, (column, _, decimals) in enumerate(columns):
            value = model_label(row[column]) if decimals is None else number(row[column], decimals)
            cells.append(f'<td style="padding:9px 10px;border-bottom:1px solid {GRID};text-align:{"left" if i == 0 else "right"}">{escape(value)}</td>')
        rows.append(f'<tr style="background:{WHITE if idx % 2 == 0 else PALE}">'+''.join(cells)+'</tr>')
    return f'<div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;font:13px Segoe UI,Arial;color:{INK}"><thead style="background:{INK}"><tr>{head}</tr></thead><tbody>'+''.join(rows)+'</tbody></table></div>'


def legend_html(names):
    return '<div style="display:flex;flex-wrap:wrap;gap:14px;margin:8px 0;color:'+MUTED+';font-size:12px">'+''.join(
        f'<span><span style="color:{MODEL_COLORS.get(name, SLATE)};font-weight:bold">●</span> {escape(model_label(name))}</span>' for name in names)+'</div>'


def classification_view(final, curves, summary, importance, cv, comparisons):
    cl = final.query("target == 'high_interest'").sort_values("test_roc_auc", ascending=False)
    cat = cl.loc[cl.model.eq("CatBoost")].iloc[0]
    ci = comparisons.query("target == 'high_interest' and model_1 == 'CatBoost' and model_2 == 'Random Forest' and metric == 'roc_auc'").iloc[0]
    cat_cv = cv.loc[cv.model.eq("CatBoost"), "test_roc_auc"]
    reg = final.query("target == 'review_count' and model in ['CatBoost', 'Random Forest', 'Ridge', 'Dummy median']").sort_values("test_mae_log")
    cards = card_grid([("ROC-AUC · CatBoost", number(cat.test_roc_auc, 3), "Независимый тест"),
                       ("Average precision", number(cat.test_average_precision, 3), "Баланс precision–recall"),
                       ("F1", number(cat.test_f1, 3), f"Порог вероятности {number(cat.threshold, 3)}"),
                       ("Тестовая выборка", number(cat.test_rows), f"{percent(cat.test_positive_share)} востребованных игр")])
    notes = panel("Почему CatBoost", f"ROC-AUC выше Random Forest на {number(ci.difference, 3)} (95% ДИ {number(ci.ci_lower, 3)}–{number(ci.ci_upper, 3)}). "
                  f"5-fold CV: {number(cat_cv.mean(), 3)} ± {number(cat_cv.std(), 3)}. На графике разбиений пунктир — обучение, сплошная линия — контроль; интервалы — ± SD пяти запусков. "
                  "Возраст имеет большой вклад. Среди продуктовых признаков выделяются режимы и локализация. Важность показывает чувствительность модели, причинная связь требует отдельной проверки.")
    table = metric_table(cl, [("model", "Модель", None), ("train_roc_auc", "AUC обуч.", 3), ("test_roc_auc", "AUC тест", 3),
                              ("test_average_precision", "AP", 3), ("test_f1", "F1", 3), ("test_precision", "Precision", 3), ("test_recall", "Recall", 3)])
    reg_table = metric_table(reg, [("model", "Модель", None), ("test_r2_log", "R² log", 3), ("test_mae_log", "MAE log", 3),
                                   ("test_rmse_log", "RMSE log", 3), ("test_r2", "R² исходн.", 3), ("test_mae", "MAE оценок", 0), ("test_rmse", "RMSE оценок", 0)])
    return widgets.VBox([widgets.HTML(cards), widgets.HTML(legend_html(["CatBoost", "Random Forest", "Logistic Regression", "Dummy"])),
                         go.FigureWidget(classification_figure(final, curves, summary, importance)), widgets.HTML(notes),
                         widgets.HTML('<h3 style="color:'+INK+';margin:12px 0 6px">Независимый тест классификации</h3>'+table),
                         widgets.HTML('<h3 style="color:'+INK+';margin:20px 0 6px">Дополнительная регрессия числа оценок</h3>'+reg_table+
                                      panel("Ограничение точности", "На шкале log(1 + число оценок) качество выше. Ошибки абсолютных значений крупных хитов остаются значительными; для продуктовых рекомендаций используется классификация.", SLATE))])


def player_figure(final, rolling):
    target = "target_avg_players_3m"
    models = ["Previous 3 months", "Last month", "Ridge", "Random Forest", "Random Forest residual", "CatBoost"]
    data = final.query("target == @target and model in @models").set_index("model").loc[models]
    validation = rolling[rolling.model.isin(models)]
    fig = grid(["Временная валидация · MAE log", "Будущий тест · MAE игроков",
                "Будущий тест · MAE log", "Будущий тест · R²"], rows=2)
    for model in models:
        group = validation[validation.model.eq(model)].sort_values("split_id")
        dates = pd.to_datetime(group.split_id).dt.strftime("%m.%Y")
        fig.add_trace(go.Scatter(x=dates, y=group.test_mae_log, mode="lines+markers", name=model_label(model),
                                 line=dict(color=MODEL_COLORS[model], width=3 if model == "Random Forest" else 1.8),
                                 marker=dict(size=6), hovertemplate=f"{model_label(model)}<br>%{{x}} · %{{y:.3f}}<extra></extra>"), row=1, col=1)
    for (column, row, col, decimals) in [("test_mae", 1, 2, 1), ("test_mae_log", 2, 1, 3)]:
        ordered = data.sort_values(column, ascending=False)
        fig.add_trace(go.Bar(x=ordered[column], y=[model_label(n) for n in ordered.index], orientation="h",
                             marker_color=[MODEL_COLORS[n] for n in ordered.index], text=[number(v, decimals) for v in ordered[column]],
                             textposition="outside", cliponaxis=False, textfont=dict(size=11),
                             hovertemplate="%{y}<br>%{x:.4f}<extra></extra>"), row=row, col=col)
        fig.update_xaxes(range=[0, ordered[column].max()*1.25], row=row, col=col)
    for column, color, label in [("test_r2", BLUE, "Исходная шкала"), ("test_r2_log", TEAL, "log(1 + игроки)")]:
        fig.add_trace(go.Bar(y=[model_label(n) for n in data.index], x=data[column], orientation="h", marker_color=color, name=label,
                             hovertemplate=label+"<br>%{y}<br>R² %{x:.3f}<extra></extra>"), row=2, col=2)
    fig.update_xaxes(range=[0, 1.05], row=2, col=2)
    fig.update_yaxes(title="MAE log", row=1, col=1)
    fig.update_layout(barmode="group")
    return chart_layout(fig, 740)


def player_view(final, rolling, selection, comparisons):
    player = final.query("target == 'target_avg_players_3m'").set_index("model")
    selected = selection.loc[selection.selected.astype(bool)].iloc[0]
    rf = player.loc[selected.model]
    residual = player.loc["Random Forest residual"]
    ci = comparisons.query("target == 'target_avg_players_3m' and model_1 == 'Random Forest residual' and model_2 == 'Last month' and metric == 'mae'").iloc[0]
    origin = pd.Timestamp(rf.split_id)
    test_period = f"{(origin + pd.DateOffset(months=1)):%m.%Y}–{(origin + pd.DateOffset(months=3)):%m.%Y}"
    cards = card_grid([("В будущем тесте", number(rf.test_games), f"Игры Steam · {test_period}"),
                       ("Выбранная модель", model_label(selected.model), f"MAE log на валидации: {number(selected.validation_mae_log, 3)}"),
                       ("MAE log · тест", number(rf.test_mae_log, 3), f"R² log {number(rf.test_r2_log, 3)}"),
                       ("MAE · RF с остатком", number(residual.test_mae, 1), f"R² {number(residual.test_r2, 3)} · игроки")])
    notes = panel("Как применить прогноз", "По шести последовательным месяцам активности оценивается среднее число игроков в следующих трёх месяцах. "
                  "Планирование обновлений и событий можно привязать к ожидаемому уровню аудитории. "
                  f"{model_label(selected.model)} выбран до будущего теста по MAE log трёх временных проверок. "
                  f"RF с остатком дополнительно снижает абсолютную MAE относительно последнего месяца на {number(-ci.difference, 1)} игрока (95% ДИ разности {number(ci.ci_lower, 1)}…{number(ci.ci_upper, 1)}).")
    tests = player.reset_index().sort_values("test_mae_log")
    early = final.query("target == 'future_reviews' and model in ['CatBoost','Random Forest','Ridge','Early rate × 2']").sort_values("test_mae_log")
    table_columns = [("model", "Модель", None), ("test_r2_log", "R² log", 3), ("test_mae_log", "MAE log", 3), ("test_rmse_log", "RMSE log", 3),
                     ("test_r2", "R² исходн.", 3), ("test_mae", "MAE исходн.", 1), ("test_rmse", "RMSE исходн.", 1)]
    return widgets.VBox([widgets.HTML(cards), widgets.HTML(legend_html(["Random Forest", "Random Forest residual", "CatBoost", "Ridge", "Previous 3 months", "Last month"])),
                         go.FigureWidget(player_figure(final, rolling)), widgets.HTML(f'<div style="font-size:12px;color:{MUTED};text-align:right"><span style="color:{BLUE}">■</span> R² исходная шкала &nbsp; <span style="color:{TEAL}">■</span> R² log(1 + игроки)</div>'), widgets.HTML(notes),
                         widgets.HTML(f'<h3 style="color:{INK}">Будущий тест · среднее число игроков</h3>'+metric_table(tests, table_columns)),
                         widgets.HTML(f'<h3 style="color:{INK};margin-top:20px">Ранний интерес · оценки на 31–90-й день</h3>'+metric_table(early, table_columns)+
                                      panel("Дополнительный сценарий", "Прогноз по первым 30 дням после выпуска основан на исторических отзывах и проверен на выпусках 2022 года. Покрытие истории ограничивает перенос выводов на новые игры.", SLATE))])


def data_view(profile, mature):
    cards = card_grid([("Каталог Steam", number(len(profile)), "Одна строка на AppID"),
                       ("Основная выборка", number(len(mature)), "Возраст ≥ 365 дней"),
                       ("Ноль оценок", percent(profile.review_count.eq(0).mean()), "Во всём каталоге"),
                       ("Ноль рекомендаций", percent(profile.recommendations.eq(0).mean()), "Отдельный счётчик Steam")])
    fig = grid(["Доступность показателей Steam", "Покрытие дополнительных данных"], rows=1)
    metrics = ["Есть оценки", "Есть рекомендации", "Есть оба показателя"]
    values = [profile.review_count.gt(0), profile.recommendations.gt(0), profile.review_count.gt(0)&profile.recommendations.gt(0)]
    counts = np.array([s.sum() for s in values])
    fig.add_trace(go.Bar(x=counts/len(profile), y=metrics, orientation="h", marker_color=[TEAL, SLATE, BLUE],
                         text=[percent(c/len(profile)) for c in counts], textposition="outside", cliponaxis=False,
                         customdata=counts, hovertemplate="%{y}<br>%{customdata:,.0f} игр · %{x:.1%}<extra></extra>"), row=1, col=1)
    sources = pd.Series({name: profile[col].notna().sum() for name, col in SOURCES.items()}).sort_values()
    fig.add_trace(go.Bar(x=sources/len(profile), y=sources.index, orientation="h", marker_color=BLUE,
                         text=[percent(c/len(profile)) for c in sources], textposition="outside", cliponaxis=False,
                         customdata=sources, hovertemplate="%{y}<br>%{customdata:,.0f} игр · %{x:.1%}<extra></extra>"), row=1, col=2)
    for col in [1,2]:
        fig.update_xaxes(tickformat=".0%", range=[0, max(.15, max(counts/len(profile)) * 1.25) if col==1 else max(.15, sources.max()/len(profile)*1.25)], row=1, col=col)
    chart_layout(fig, 360)
    mismatch = (profile.review_count.gt(0)&profile.recommendations.eq(0)).sum()
    return widgets.VBox([widgets.HTML(cards), go.FigureWidget(fig),
                         widgets.HTML(panel("Охват пользовательских оценок", f"У {number(mismatch)} игр есть положительные или отрицательные оценки при нулевом счётчике рекомендаций. "
                                            "Для основной задачи выбрана сумма оценок; нули сохранены, доля положительных рассчитывается при наличии оценок.")),
                         widgets.HTML(panel("Источники и границы использования", "Данные каталога отражают состояние на дату сбора. Свежесть отдельных карточек различается. "
                                            "Внешние платформы связаны по названиям и имеют неполное покрытие; они служат для контекстного обогащения. "
                                            "В исторических наборах используются доступные отзывы и месяцы активности. "
                                            "Сведения о фактической выручке, затратах и прибыли отсутствуют. Показатели интереса применяются для оценки потенциальной востребованности продукта.", SLATE))])


def build_dashboard(profile, final, curves, summary, importance, cv, comparisons, rolling, selection):
    profile = prepare_profile(profile)
    mature = cohort_sample(profile)
    style = {"description_width": "initial"}
    genre = widgets.Dropdown(description="Жанр", options=["Все", *sorted(mature.primary_genre.unique())], style=style,
                             layout=widgets.Layout(width="35%", min_width="180px"))
    cohort = widgets.Dropdown(description="Выпуск", options=["Все", *[x for x in COHORTS if x in mature.cohort.unique()]], style=style,
                              layout=widgets.Layout(width="27%", min_width="145px"))
    price = widgets.Dropdown(description="Цена", options=["Все", *PRICES], style=style,
                             layout=widgets.Layout(width="24%", min_width="145px"))
    reset = widgets.Button(description="Сбросить", icon="undo", layout=widgets.Layout(width="110px"))
    cards = widgets.HTML()
    insights = widgets.HTML()
    notes = widgets.HTML()
    charts = widgets.Box(layout=widgets.Layout(width="100%", display="flex", flex_flow="column"))

    def update(change=None):
        selected = filter_games(mature, genre.value, cohort.value, price.value)
        cards.value = overview_cards(selected)
        insights.value, notes.value = overview_notes(selected)
        old = charts.children
        charts.children = (go.FigureWidget(overview_figure(selected)),)
        for child in old:
            child.close()

    def reset_filters(button):
        for widget in [genre, cohort, price]:
            widget.unobserve(update, names="value")
        try:
            genre.value = cohort.value = price.value = "Все"
        finally:
            for widget in [genre, cohort, price]:
                widget.observe(update, names="value")
        update()

    for widget in [genre, cohort, price]:
        widget.observe(update, names="value")
    reset.on_click(reset_filters)
    update()
    controls = widgets.Box([genre, cohort, price, reset], layout=widgets.Layout(display="flex", flex_flow="row wrap", align_items="center", width="100%", grid_gap="7px"))
    overview = widgets.VBox([widgets.HTML('<p style="color:'+MUTED+';font-size:13px;margin:8px 0">Фильтры применяются ко всем шести диаграммам. Доля востребованных = игры с ≥100 оценками / все игры в группе.</p>'),
                             controls, cards, insights, charts, notes])
    tabs = widgets.Tab(children=[overview, classification_view(final, curves, summary, importance, cv, comparisons),
                                 player_view(final, rolling, selection, comparisons), data_view(profile, mature)])
    for i, title in enumerate(["Характеристики игры", "Качество моделей", "Прогноз аудитории", "Данные и охват"]):
        tabs.set_title(i, title)
    header = widgets.HTML(f'<div style="background:{INK};color:{WHITE};border-radius:12px;padding:22px 24px;margin:0 0 10px;'
                          'font-family:Segoe UI,Arial"><div style="font-size:12px;letter-spacing:1.4px;color:#A9DAD9">STEAM · АНАЛИТИКА ИГРОВОЙ АУДИТОРИИ</div>'
                          '<div style="font-size:26px;font-weight:700;margin:5px 0">Востребованность и удержание игроков</div>'
                          '<div style="font-size:14px;color:#D2DFE9;line-height:1.5">Выбор характеристик игры и планирование работы с аудиторией на основе данных цифровых платформ.</div></div>')
    return widgets.VBox([header, tabs], layout=widgets.Layout(width="100%", min_width="0"))
