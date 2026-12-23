"""Методы подготовки признаков и оценки моделей для ноутбука 2_4."""

from collections import Counter
import json
import time

import numpy as np
import pandas as pd
from catboost import CatBoostClassifier, CatBoostRegressor
from sklearn.compose import ColumnTransformer
from sklearn.dummy import DummyClassifier
from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.metrics import (
    average_precision_score, f1_score, mean_absolute_error, mean_squared_error,
    precision_recall_curve, precision_score, r2_score, recall_score, roc_auc_score,
)
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import MultiLabelBinarizer, OneHotEncoder, StandardScaler
from sklearn.model_selection import GroupShuffleSplit, StratifiedKFold, train_test_split


SEEDS = (11, 21, 42, 73, 101)
TEST_SIZES = (0.2, 0.3)
THREADS = 4
BASE_NUMERIC = ["price", "release_year"]
PRODUCT_NUMERIC = [
    "price", "catalog_age_days", "genre_count", "category_count",
    "supported_language_count", "listed_audio_language_count", "platform_count",
    "windows", "mac", "linux", "required_age", "achievements", "dlc_count",
    "has_single_player", "has_multiplayer", "has_coop", "description_chars",
]
PRODUCT_LISTS = {"genre_labels": 40, "category_labels": 65, "supported_languages": 40}
PLAYER_HISTORY = [
    "avg_players_last_month", "avg_players_lag_1m", "peak_players_last_month",
    "avg_players_3m", "avg_players_6m", "avg_players_prior_3m",
    "change_players_3m", "std_players_3m", "avg_peak_players_3m",
]
RF_DEFAULT = {"n_estimators": 60, "max_depth": 14, "min_samples_leaf": 8}
CAT_DEFAULT = {"iterations": 220, "depth": 6, "learning_rate": 0.1}
CLASS_MODELS = ("Dummy", "Logistic Regression", "Random Forest", "CatBoost")
REG_MODELS = ("Dummy median", "Dummy mean", "Ridge", "Random Forest", "CatBoost")


def labels(value):
    if not isinstance(value, (list, tuple, np.ndarray)):
        return ()
    return tuple(dict.fromkeys(str(item).strip() for item in value if str(item).strip()))


def prepare_catalog(frame):
    """Только построчные преобразования, не зависящие от других игр."""
    frame = frame.copy()
    for column in [*PRODUCT_LISTS, "developers", "publishers"]:
        frame[column] = frame[column].map(labels)
    for source, target in [("genre_labels", "primary_genre"),
                           ("developers", "primary_developer"),
                           ("publishers", "primary_publisher")]:
        frame[target] = frame[source].map(lambda values: values[0] if values else "Не указано")
    return frame


def catalog_design(train, test, feature_set):
    """Словари многозначных категорий определяются только по train."""
    if feature_set == "base":
        numeric, categories, lists = BASE_NUMERIC, ["primary_genre"], {}
    else:
        numeric = list(PRODUCT_NUMERIC)
        categories, lists = ["primary_genre"], PRODUCT_LISTS
        if feature_set == "product_without_age":
            numeric.remove("catalog_age_days")
        if feature_set == "product_identity":
            categories += ["primary_developer", "primary_publisher"]

    left = [train[numeric].astype("float32"), train[categories].astype(str)]
    right = [test[numeric].astype("float32"), test[categories].astype(str)]
    for column, limit in lists.items():
        frequency = Counter(label for row in train[column] for label in row)
        classes = sorted(label for label, count in frequency.most_common(limit) if count >= 30)
        allowed = set(classes)
        encoder = MultiLabelBinarizer(classes=classes)
        first = encoder.fit_transform([tuple(x for x in row if x in allowed) for row in train[column]])
        second = encoder.transform([tuple(x for x in row if x in allowed) for row in test[column]])
        names = [f"{column}__{value}" for value in classes]
        left.append(pd.DataFrame(first.astype("float32"), index=train.index, columns=names))
        right.append(pd.DataFrame(second.astype("float32"), index=test.index, columns=names))
        left.append(train[column].map(lambda x: float(not x)).rename(f"{column}__missing"))
        right.append(test[column].map(lambda x: float(not x)).rename(f"{column}__missing"))
    return pd.concat(left, axis=1), pd.concat(right, axis=1), categories


def player_design(train, test, feature_set="history"):
    columns = PLAYER_HISTORY if feature_set == "history" else ["avg_players_last_month"]

    def transform(frame):
        result = frame[columns].astype("float32").copy()
        for column in columns:
            values = result[column]
            result[column] = np.sign(values) * np.log1p(np.abs(values))
        if feature_set == "history":
            month = frame["calendar_month"]
            result["month_sin"] = np.sin(2 * np.pi * month / 12).astype("float32")
            result["month_cos"] = np.cos(2 * np.pi * month / 12).astype("float32")
        return result

    return transform(train), transform(test), []


def early_review_design(train, test, feature_set="early"):
    def transform(frame):
        result = pd.DataFrame(index=frame.index)
        for column in ["early_reviews", "early_positive_reviews"]:
            result[column] = np.log1p(frame[column]).astype("float32")
        result["early_positive_share"] = frame["early_positive_share"].astype("float32")
        result["release_month"] = frame["release_date"].dt.month.astype("float32")
        result["release_year"] = frame["release_date"].dt.year.astype("float32")
        return result

    return transform(train), transform(test), []


def sklearn_transform(columns, categorical, scale):
    numeric = [column for column in columns if column not in categorical]
    steps = [("imputer", SimpleImputer(strategy="median", add_indicator=True, keep_empty_features=True))]
    if scale:
        steps.append(("scale", StandardScaler()))
    transformers = [("numeric", Pipeline(steps), numeric)]
    if categorical:
        transformers.append(("category", OneHotEncoder(
            handle_unknown="infrequent_if_exist", min_frequency=25, dtype=np.float32,
        ), categorical))
    return ColumnTransformer(transformers, sparse_threshold=0.3)


def fit_predict(task, model_name, X_train, X_test, y_train, categorical, params=None,
                seed=42, fit_scale="log1p", cat_impute=False):
    """Обучение, измерение времени и предсказания. Все импутации обучаются на train."""
    params = params or {}
    started = time.perf_counter()
    classification = task == "classification"
    y = np.asarray(y_train)
    target = y if classification or fit_scale == "raw" else np.log1p(y)

    if model_name == "CatBoost":
        options = dict(CAT_DEFAULT, **params)
        algorithm = CatBoostClassifier if classification else CatBoostRegressor
        model = algorithm(**options, random_seed=seed, thread_count=THREADS,
                          verbose=False, allow_writing_files=False)
        if cat_impute:
            numeric = [column for column in X_train if column not in categorical]
            medians = X_train[numeric].median().fillna(0)
            X_train = X_train.copy()
            X_test = X_test.copy()
            X_train[numeric] = X_train[numeric].fillna(medians)
            X_test[numeric] = X_test[numeric].fillna(medians)
        model.fit(X_train, target, cat_features=categorical)
    else:
        if model_name == "Random Forest":
            algorithm = RandomForestClassifier if classification else RandomForestRegressor
            options = dict(RF_DEFAULT, **params)
            max_features = "sqrt" if classification or X_train.shape[1] > 20 else 0.7
            model = algorithm(**options, random_state=seed, n_jobs=THREADS,
                              max_features=max_features, max_samples=0.75)
        elif model_name == "Logistic Regression":
            model = LogisticRegression(max_iter=400, solver="lbfgs", random_state=seed)
        elif model_name == "Ridge":
            model = Ridge(alpha=1.0, solver="lsqr")
        elif model_name == "Dummy":
            model = DummyClassifier(strategy="prior")
        else:
            raise ValueError(f"Неизвестная модель: {model_name}")
        prepare = sklearn_transform(X_train.columns, categorical, model_name in ("Logistic Regression", "Ridge"))
        model = Pipeline([("prepare", prepare), ("model", model)])
        model.fit(X_train, target)

    training_seconds = time.perf_counter() - started

    def predict(values):
        if classification:
            return model.predict_proba(values)[:, 1]
        predicted = model.predict(values)
        if fit_scale == "log1p":
            predicted = np.expm1(np.clip(predicted, 0, 30))
        return np.maximum(predicted, 0)

    started = time.perf_counter()
    test_prediction = predict(X_test)
    prediction_seconds = time.perf_counter() - started
    train_prediction = predict(X_train)
    return model, train_prediction, test_prediction, training_seconds, prediction_seconds


def threshold_for_f1(y, probabilities):
    precision, recall, thresholds = precision_recall_curve(y, probabilities)
    score = 2 * precision[:-1] * recall[:-1] / np.maximum(precision[:-1] + recall[:-1], 1e-12)
    return float(thresholds[np.argmax(score)]) if len(thresholds) else 0.5


def classification_metrics(y, probability, threshold):
    predicted = np.asarray(probability) >= threshold
    return {
        "roc_auc": roc_auc_score(y, probability),
        "average_precision": average_precision_score(y, probability),
        "precision": precision_score(y, predicted, zero_division=0),
        "recall": recall_score(y, predicted, zero_division=0),
        "f1": f1_score(y, predicted, zero_division=0),
    }


def regression_metrics(y, predicted):
    y = np.asarray(y, dtype=float)
    predicted = np.asarray(predicted, dtype=float)
    log_y, log_predicted = np.log1p(y), np.log1p(predicted)
    return {
        "mae": mean_absolute_error(y, predicted),
        "rmse": np.sqrt(mean_squared_error(y, predicted)),
        "r2": r2_score(y, predicted),
        "mae_log": mean_absolute_error(log_y, log_predicted),
        "rmse_log": np.sqrt(mean_squared_error(log_y, log_predicted)),
        "r2_log": r2_score(log_y, log_predicted),
    }


def baseline_predictions(model, train, test, y_train):
    if model == "Dummy median":
        value = float(np.median(y_train))
    elif model == "Dummy mean":
        value = float(np.mean(y_train))
    else:
        column, multiplier = {
            "Previous 3 months": ("avg_players_3m", 1),
            "Last month": ("avg_players_last_month", 1),
            "Early rate × 2": ("early_reviews", 2),
        }[model]
        return np.asarray(train[column]) * multiplier, np.asarray(test[column]) * multiplier
    return np.full(len(train), value), np.full(len(test), value)


def evaluate_split(task, target, train, test, design, feature_set, models, settings,
                   protocol, split_id, test_size=None, seed=42, key=None,
                   thresholds=None, label_threshold=None, cat_impute=False, fit_scale="log1p",
                   keep_models=False):
    X_train, X_test, categories = design(train, test, feature_set)
    y_train = train[target].to_numpy()
    y_test = test[target].to_numpy()
    records, predictions, fitted = [], {}, {}
    for name in models:
        started = time.perf_counter()
        if task == "classification" and name == "Dummy":
            train_pred = np.full(len(train), y_train.mean())
            test_pred = np.full(len(test), y_train.mean())
            model, train_seconds, predict_seconds = None, 0.0, time.perf_counter() - started
        elif task == "regression" and name not in ("Ridge", "Random Forest", "CatBoost"):
            train_pred, test_pred = baseline_predictions(name, train, test, y_train)
            model, train_seconds, predict_seconds = None, 0.0, time.perf_counter() - started
        else:
            model, train_pred, test_pred, train_seconds, predict_seconds = fit_predict(
                task, name, X_train, X_test, y_train, categories,
                settings.get(name), seed, fit_scale, cat_impute,
            )
        row = {
            "task": task, "target": target, "model": name, "feature_set": feature_set,
            "protocol": protocol, "split_id": split_id, "test_size": test_size,
            "random_state": seed, "train_rows": len(train), "test_rows": len(test),
            "train_games": train[key].nunique() if key else len(train),
            "test_games": test[key].nunique() if key else len(test),
            "feature_columns": X_train.shape[1], "fit_scale": fit_scale if task == "regression" else None,
            "params": json.dumps(settings.get(name, {}), ensure_ascii=False),
            "training_seconds": train_seconds, "prediction_seconds": predict_seconds,
        }
        if task == "classification":
            threshold = thresholds.get(name, 0.5) if thresholds else 0.5
            row.update(label_threshold=label_threshold, threshold=threshold,
                       train_positive_share=float(y_train.mean()), test_positive_share=float(y_test.mean()))
            train_metrics = classification_metrics(y_train, train_pred, threshold)
            test_metrics = classification_metrics(y_test, test_pred, threshold)
        else:
            train_metrics = regression_metrics(y_train, train_pred)
            test_metrics = regression_metrics(y_test, test_pred)
        row.update({f"train_{k}": v for k, v in train_metrics.items()})
        row.update({f"test_{k}": v for k, v in test_metrics.items()})
        records.append(row)
        if keep_models:
            predictions[name] = np.asarray(test_pred)
            fitted[name] = model
        print(f"{protocol} {split_id} | {name} | "
              f"{('AUC=' + format(row['test_roc_auc'], '.3f')) if task == 'classification' else ('R²(log)=' + format(row['test_r2_log'], '.3f'))}", flush=True)
    return records, predictions, fitted, (X_train, X_test, categories) if keep_models else None


def repeated_summary(frame, metric_columns):
    group = ["task", "target", "protocol", "feature_set", "test_size", "model"]
    aggregations = {"runs": ("split_id", "size")}
    for metric in metric_columns:
        for sample in ("train", "test"):
            column = f"{sample}_{metric}"
            aggregations[f"{column}_mean"] = (column, "mean")
            aggregations[f"{column}_sd"] = (column, "std")
    aggregations["training_seconds_mean"] = ("training_seconds", "mean")
    return frame.groupby(group, dropna=False).agg(**aggregations).reset_index()


def bootstrap_difference(y, first, second, metric, samples=1000, seed=42):
    y, first, second = map(np.asarray, (y, first, second))
    generator = np.random.default_rng(seed)
    if metric == "roc_auc":
        measure = roc_auc_score
        strata = [np.flatnonzero(y == value) for value in np.unique(y)]
        differences = []
        for _ in range(samples):
            index = np.concatenate([generator.choice(group, len(group), replace=True) for group in strata])
            differences.append(measure(y[index], first[index]) - measure(y[index], second[index]))
        observed = measure(y, first) - measure(y, second)
    else:
        if metric == "mae_log":
            errors = np.abs(np.log1p(y) - np.log1p(first)) - np.abs(np.log1p(y) - np.log1p(second))
        elif metric == "mae":
            errors = np.abs(y - first) - np.abs(y - second)
        else:
            raise ValueError(metric)
        observed = errors.mean()
        differences = [errors[generator.integers(len(errors), size=len(errors))].mean() for _ in range(samples)]
    low, high = np.quantile(differences, [0.025, 0.975])
    return {"metric": metric, "difference": observed, "ci_lower": low, "ci_upper": high,
            "bootstrap_replicates": samples}


def feature_importances(model, feature_columns, target, model_name):
    if model_name == "CatBoost":
        names, values = list(feature_columns), model.get_feature_importance()
    elif model_name == "Random Forest":
        names = model.named_steps["prepare"].get_feature_names_out()
        values = model.named_steps["model"].feature_importances_
    elif model_name in ("Ridge", "Logistic Regression"):
        names = model.named_steps["prepare"].get_feature_names_out()
        values = np.asarray(model.named_steps["model"].coef_).ravel()
    else:
        return pd.DataFrame()
    return pd.DataFrame({"target": target, "model": model_name, "feature": names,
                         "importance": np.abs(values), "signed_value": values})


def write_table(frame, directory, name):
    frame.to_csv(directory / f"{name}_2_4.csv", index=False, encoding="utf-8-sig")


def tune_on_split(task, target, train, test, design, feature_set, prefix, key,
                  fit_scale="log1p"):
    """Небольшая сетка параметров на единственной заранее выделенной валидации."""
    grids = {
        "Random Forest": [RF_DEFAULT, {"n_estimators": 80, "max_depth": 20, "min_samples_leaf": 5}],
        "CatBoost": [CAT_DEFAULT, {"iterations": 350, "depth": 7, "learning_rate": 0.09}],
    }
    rows, selected = [], {}
    score = "test_roc_auc" if task == "classification" else "test_mae_log"
    for model, candidates in grids.items():
        evaluated = []
        for i, parameters in enumerate(candidates):
            result, *_ = evaluate_split(task, target, train, test, design, feature_set, [model],
                                        {model: parameters}, "tuning", f"{prefix}_{model}_{i}",
                                        key=key, fit_scale=fit_scale)
            evaluated.extend(result)
        best = (max if task == "classification" else min)(evaluated, key=lambda row: row[score])
        selected[model] = json.loads(best["params"])
        rows.extend(evaluated)
    return selected, rows


def catalog_experiments(catalog, directory):
    """Классификация востребованности и дополнительная регрессия числа оценок."""
    data = prepare_catalog(catalog.loc[catalog["catalog_age_days"].ge(365) & catalog["review_count"].notna()])
    data["high_interest"] = data["review_count"].ge(100).astype(int)
    development, final = train_test_split(data, test_size=0.15, random_state=2026,
                                          stratify=data["high_interest"])
    pilot_train, pilot_test = train_test_split(development, test_size=0.2, random_state=42,
                                               stratify=development["high_interest"])
    print(f"Каталог: {len(data):,} игр, dev {len(development):,}, финальный тест {len(final):,}", flush=True)
    pilot = []
    for feature_set in ("base", "product", "product_without_age", "product_identity"):
        names = CLASS_MODELS if feature_set in ("base", "product") else ("CatBoost",)
        result, *_ = evaluate_split("classification", "high_interest", pilot_train, pilot_test,
                                    catalog_design, feature_set, names, {}, "features", feature_set,
                                    label_threshold=100, key="AppID")
        pilot.extend(result)
    result, *_ = evaluate_split("classification", "high_interest", pilot_train, pilot_test, catalog_design,
                                "product", ["CatBoost"], {}, "features", "median_impute",
                                label_threshold=100, key="AppID", cat_impute=True)
    pilot.extend(result)
    # Порог и альтернативный счётчик проверяются на одних и тех же играх.
    for field, cut in [("recommendations", 100), ("review_count", float(pilot_train["review_count"].quantile(0.9)))]:
        train, test = pilot_train.copy(), pilot_test.copy()
        name = f"high_{field}_sensitivity"
        for frame in (train, test):
            frame[name] = frame[field].ge(cut).astype(int)
        result, *_ = evaluate_split("classification", name, train, test, catalog_design,
                                    "product", ["Dummy", "Random Forest", "CatBoost"], {},
                                    "target_sensitivity", field, label_threshold=cut, key="AppID")
        pilot.extend(result)

    # Основной набор характеристик сохраняется единым для всех моделей.
    cls_settings, tuning = tune_on_split("classification", "high_interest", pilot_train, pilot_test,
                                         catalog_design, "product", "catalog", "AppID")
    pilot.extend(tuning)
    write_table(pd.DataFrame(pilot), directory, "catalog_classification_pilot")

    repeated = []
    for size in TEST_SIZES:
        for seed in SEEDS:
            train, test = train_test_split(development, test_size=size, random_state=seed,
                                           stratify=development["high_interest"])
            result, *_ = evaluate_split("classification", "high_interest", train, test, catalog_design,
                                        "product", CLASS_MODELS, cls_settings, "repeated_holdout", f"{size}_{seed}",
                                        size, seed, "AppID", label_threshold=100)
            repeated.extend(result)
    cls_rows = pd.DataFrame(repeated)
    cls_summary = repeated_summary(cls_rows, ["roc_auc", "average_precision", "precision", "recall", "f1"])
    write_table(cls_rows, directory, "classification_split_metrics")
    write_table(cls_summary, directory, "classification_summary")

    # Кросс-валидация выполняется только в development.
    cv_rows = []
    folds = StratifiedKFold(n_splits=5, shuffle=True, random_state=42)
    for fold, (train_idx, test_idx) in enumerate(folds.split(development, development["high_interest"]), 1):
        result, *_ = evaluate_split("classification", "high_interest", development.iloc[train_idx],
                                    development.iloc[test_idx], catalog_design, "product",
                                    ["Random Forest", "CatBoost"], cls_settings, "stratified_cv", f"fold_{fold}",
                                    0.2, 42, "AppID", label_threshold=100)
        cv_rows.extend(result)
    write_table(pd.DataFrame(cv_rows), directory, "classification_cv")

    # Пороги определяем по внутренней валидации до открытия финального теста.
    _, calibration_pred, _, _ = evaluate_split("classification", "high_interest", pilot_train, pilot_test,
                                               catalog_design, "product", CLASS_MODELS, cls_settings,
                                               "threshold_selection", "pilot", key="AppID", label_threshold=100,
                                               keep_models=True)
    thresholds = {name: threshold_for_f1(pilot_test["high_interest"], prediction)
                  for name, prediction in calibration_pred.items()}
    cls_final, cls_pred, cls_models, matrices = evaluate_split(
        "classification", "high_interest", development, final, catalog_design, "product", CLASS_MODELS,
        cls_settings, "independent_test", "catalog_final", 0.15, 2026, "AppID", thresholds, 100, keep_models=True)
    selected_classifier = cls_rows.groupby("model")["test_roc_auc"].mean().idxmax()
    importance = [feature_importances(model, matrices[1].columns, "high_interest", name)
                  for name, model in cls_models.items() if name != "Dummy"]
    cohorts = []
    for name in CLASS_MODELS:
        for cohort, mask in {
            "pre_2020": final["release_year"].lt(2020),
            "2020_2024": final["release_year"].between(2020, 2024),
            "2025_eligible": final["release_year"].eq(2025),
            "source_update_known": final["source_updated_at"].notna(),
            "source_update_unknown": final["source_updated_at"].isna(),
        }.items():
            if final.loc[mask, "high_interest"].nunique() == 2:
                cohorts.append({"model": name, "cohort": cohort, "rows": int(mask.sum()),
                                "positive_share": final.loc[mask, "high_interest"].mean(),
                                **classification_metrics(final.loc[mask, "high_interest"], cls_pred[name][mask.to_numpy()], thresholds[name])})
    write_table(pd.DataFrame(cohorts), directory, "classification_cohort_sensitivity")

    # Групповая перестановочная важность — только на независимой выборке.
    X_test = matrices[1]
    X_sample = X_test.sample(n=min(5000, len(X_test)), random_state=42)
    y_sample = final.loc[X_sample.index, "high_interest"]
    model = cls_models[selected_classifier]
    if model is not None:
        auc = roc_auc_score(y_sample, model.predict_proba(X_sample)[:, 1])
        groups = {
            "возраст": ["catalog_age_days"], "цена": ["price"],
            "жанры": [c for c in X_sample if c.startswith("genre_") or c == "primary_genre"],
            "категории и режимы": [c for c in X_sample if c.startswith("category_") or c.startswith("has_")],
            "локализация": [c for c in X_sample if c.startswith("supported_language") or c == "listed_audio_language_count"],
            "платформы": ["windows", "mac", "linux", "platform_count"],
            "другие характеристики": ["required_age", "achievements", "dlc_count", "description_chars"],
        }
        rng = np.random.default_rng(42)
        group_rows = []
        for name, columns in groups.items():
            losses = []
            for _ in range(3):
                permuted = X_sample.copy()
                permuted[columns] = X_sample[columns].iloc[rng.permutation(len(X_sample))].to_numpy()
                losses.append(auc - roc_auc_score(y_sample, model.predict_proba(permuted)[:, 1]))
            group_rows.append({"model": selected_classifier, "group": name,
                               "auc_decrease_mean": np.mean(losses), "auc_decrease_sd": np.std(losses, ddof=1),
                               "rows": len(X_sample)})
        write_table(pd.DataFrame(group_rows), directory, "classification_group_importance")
    del cls_models, matrices, X_test, X_sample

    # Дополнительная регрессия накопленного числа оценок на тех же играх.
    reg_pilot = []
    for feature_set in ("base", "product"):
        result, *_ = evaluate_split("regression", "review_count", pilot_train, pilot_test, catalog_design,
                                    feature_set, REG_MODELS, {}, "features", feature_set, key="AppID")
        reg_pilot.extend(result)
    result, *_ = evaluate_split("regression", "review_count", pilot_train, pilot_test, catalog_design,
                                "product", ["CatBoost"], {}, "target_scale", "raw", key="AppID", fit_scale="raw")
    reg_pilot.extend(result)
    reg_settings, tuning = tune_on_split("regression", "review_count", pilot_train, pilot_test, catalog_design,
                                         "product", "catalog_regression", "AppID")
    reg_pilot.extend(tuning)
    write_table(pd.DataFrame(reg_pilot), directory, "catalog_regression_pilot")
    regression_rows = []
    for size in TEST_SIZES:
        for seed in SEEDS:
            train, test = train_test_split(development, test_size=size, random_state=seed,
                                           stratify=development["high_interest"])
            result, *_ = evaluate_split("regression", "review_count", train, test, catalog_design, "product",
                                        REG_MODELS, reg_settings, "repeated_holdout", f"{size}_{seed}", size, seed, "AppID")
            regression_rows.extend(result)
    reg_final, reg_pred, reg_models, matrices = evaluate_split(
        "regression", "review_count", development, final, catalog_design, "product", REG_MODELS,
        reg_settings, "independent_test", "catalog_final", 0.15, 2026, "AppID", keep_models=True)
    importance.extend(feature_importances(model, matrices[1].columns, "review_count", name)
                      for name, model in reg_models.items() if model is not None)
    del reg_models, matrices

    return {
        "classification_pilot": pd.DataFrame(pilot), "classification_rows": cls_rows,
        "classification_summary": cls_summary, "classification_cv": pd.DataFrame(cv_rows),
        "classification_final": pd.DataFrame(cls_final), "classification_predictions": cls_pred,
        "classifier": selected_classifier, "classification_thresholds": thresholds,
        "regression_pilot": pd.DataFrame(reg_pilot), "regression_rows": pd.DataFrame(regression_rows),
        "regression_final": pd.DataFrame(reg_final), "regression_predictions": reg_pred,
        "final": final[["AppID", "release_year", "high_interest", "review_count"]].copy(),
        "importance": pd.concat(importance, ignore_index=True),
    }


def player_experiments(players, directory):
    """Групповые holdout и реальный прогноз на последующий период."""
    # Квартальные моменты прогнозирования: целевые трёхмесячные окна не перекрываются внутри игры.
    data = players.loc[players["calendar_month"].isin([3, 6, 9, 12])].copy()
    final_origin = data["as_of_month"].max()
    final = data.loc[data["as_of_month"].eq(final_origin)]
    development = data.loc[data["target_end_month"].le(final_origin)]
    pilot_origin = development["as_of_month"].drop_duplicates().sort_values().iloc[-2]
    pilot_train = development.loc[development["target_end_month"].le(pilot_origin)]
    pilot_test = development.loc[development["as_of_month"].eq(pilot_origin)]
    models = ("Dummy median", "Dummy mean", "Previous 3 months", "Last month", "Ridge", "Random Forest", "CatBoost")
    pilot = []
    for feature_set in ("last_month", "history"):
        names = ("Random Forest", "CatBoost") if feature_set == "last_month" else models
        rows, *_ = evaluate_split("regression", "target_avg_players_3m", pilot_train, pilot_test,
                                  player_design, feature_set, names, {}, "forecast_features", feature_set, key="steam_appid")
        pilot.extend(rows)
    rows, *_ = evaluate_split("regression", "target_avg_players_3m", pilot_train, pilot_test, player_design,
                              "history", ["CatBoost"], {}, "forecast_scale", "raw", key="steam_appid", fit_scale="raw")
    pilot.extend(rows)
    settings, tuning = tune_on_split("regression", "target_avg_players_3m", pilot_train, pilot_test,
                                     player_design, "history", "players", "steam_appid")
    pilot.extend(tuning)
    write_table(pd.DataFrame(pilot), directory, "player_forecast_pilot")

    # 80/20 и 70/30 по уникальным AppID, чтобы записи одной игры не попадали в разные части.
    repeated = []
    for size in TEST_SIZES:
        for seed in SEEDS:
            splitter = GroupShuffleSplit(n_splits=1, test_size=size, random_state=seed)
            i, j = next(splitter.split(development, groups=development["steam_appid"]))
            train, test = development.iloc[i], development.iloc[j]
            assert set(train["steam_appid"]).isdisjoint(test["steam_appid"])
            rows, *_ = evaluate_split("regression", "target_avg_players_3m", train, test, player_design,
                                      "history", models, settings, "group_holdout", f"{size}_{seed}", size, seed, "steam_appid")
            repeated.extend(rows)
    write_table(pd.DataFrame(repeated), directory, "player_group_split_metrics")

    rolling = []
    validation_origins = development["as_of_month"].drop_duplicates().sort_values().iloc[-7:-1:2]
    for origin in validation_origins:
        train = development.loc[development["target_end_month"].le(origin)]
        test = development.loc[development["as_of_month"].eq(origin)]
        assert train["target_end_month"].max() <= test["as_of_month"].min()
        rows, *_ = evaluate_split("regression", "target_avg_players_3m", train, test, player_design,
                                  "history", models, settings, "rolling_origin", str(origin.date()), key="steam_appid")
        rolling.extend(rows)
    rolling_frame = pd.DataFrame(rolling)
    write_table(rolling_frame, directory, "player_temporal_validation")
    selected = rolling_frame.groupby("model")["test_mae_log"].mean().idxmin()
    assert development["target_end_month"].max() <= final["as_of_month"].min()
    results, predictions, fitted, matrices = evaluate_split(
        "regression", "target_avg_players_3m", development, final, player_design, "history", models, settings,
        "future_test", str(final_origin.date()), key="steam_appid", keep_models=True)
    importance = pd.concat([feature_importances(model, matrices[1].columns, "target_avg_players_3m", name)
                            for name, model in fitted.items() if model is not None], ignore_index=True)
    return {"pilot": pd.DataFrame(pilot), "repeated": pd.DataFrame(repeated), "rolling": rolling_frame,
            "final_metrics": pd.DataFrame(results), "predictions": predictions, "selected": selected,
            "final": final[["steam_appid", "as_of_month", "target_start_month", "target_end_month", "target_avg_players_3m"]],
            "importance": importance, "train_max_target_end": development["target_end_month"].max()}


def early_review_experiment(frame):
    """Дополнительный прогноз доступных отзывов, а не количества всех отзывов Steam."""
    observed = frame.loc[frame["early_reviews"].gt(0)]
    cutoff = pd.Timestamp("2022-01-01")
    train = observed.loc[observed["target_end_date"].lt(cutoff)]
    test = observed.loc[observed["release_date"].ge(cutoff)]
    assert train["target_end_date"].max() < test["release_date"].min()
    metrics, predictions, fitted, matrices = evaluate_split(
        "regression", "future_reviews", train, test, early_review_design, "early",
        ("Dummy median", "Dummy mean", "Early rate × 2", "Ridge", "Random Forest", "CatBoost"),
        {}, "historical_future_test", "2022", key="app_id", keep_models=True)
    importance = pd.concat([feature_importances(model, matrices[1].columns, "future_reviews", name)
                            for name, model in fitted.items() if model is not None], ignore_index=True)
    return {"metrics": pd.DataFrame(metrics), "predictions": predictions, "importance": importance,
            "final": test[["app_id", "release_date", "target_end_date", "future_reviews"]],
            "train_max_target_end": train["target_end_date"].max()}


def residual_player_split(train, test, model_name, anchor, protocol, split_id,
                          test_size=None, seed=42, keep_model=False):
    """Прогноз логарифмического изменения относительно наблюдаемого уровня игроков."""
    X_train, X_test, _ = player_design(train, test)
    target = "target_avg_players_3m"
    y_train = train[target].to_numpy(dtype=float)
    y_test = test[target].to_numpy(dtype=float)
    base_train = np.log1p(train[anchor].to_numpy(dtype=float))
    base_test = np.log1p(test[anchor].to_numpy(dtype=float))
    if model_name == "CatBoost":
        params = dict(CAT_DEFAULT)
        estimator = CatBoostRegressor(**params, random_seed=seed, thread_count=THREADS,
                                      verbose=False, allow_writing_files=False)
    else:
        params = dict(RF_DEFAULT)
        estimator = RandomForestRegressor(**params, random_state=seed, n_jobs=THREADS,
                                           max_features=0.7, max_samples=0.75)
    started = time.perf_counter()
    estimator.fit(X_train, np.log1p(y_train) - base_train)
    training_seconds = time.perf_counter() - started

    def restore(features, baseline):
        return np.expm1(np.clip(baseline + estimator.predict(features), 0, 30))

    started = time.perf_counter()
    test_prediction = restore(X_test, base_test)
    prediction_seconds = time.perf_counter() - started
    train_prediction = restore(X_train, base_train)
    row = {
        "task": "regression", "target": target, "model": model_name + " residual",
        "feature_set": "history_residual", "protocol": protocol, "split_id": split_id,
        "test_size": test_size, "random_state": seed, "train_rows": len(train), "test_rows": len(test),
        "train_games": train["steam_appid"].nunique(), "test_games": test["steam_appid"].nunique(),
        "feature_columns": X_train.shape[1], "fit_scale": "log_delta", "anchor": anchor,
        "params": json.dumps(params), "training_seconds": training_seconds,
        "prediction_seconds": prediction_seconds,
    }
    row.update({f"train_{k}": v for k, v in regression_metrics(y_train, train_prediction).items()})
    row.update({f"test_{k}": v for k, v in regression_metrics(y_test, test_prediction).items()})
    print(f"{protocol} {split_id} | {model_name} residual, {anchor} | R²(log)={row['test_r2_log']:.3f}", flush=True)
    return row, test_prediction, estimator if keep_model else None


def residual_player_experiment(players, directory):
    """Дополнительная заранее заданная постановка с привязкой к масштабу конкретной игры."""
    data = players.loc[players["calendar_month"].isin([3, 6, 9, 12])].copy()
    final_origin = data["as_of_month"].max()
    final = data.loc[data["as_of_month"].eq(final_origin)]
    development = data.loc[data["target_end_month"].le(final_origin)]
    pilot_origin = development["as_of_month"].drop_duplicates().sort_values().iloc[-2]
    pilot_train = development.loc[development["target_end_month"].le(pilot_origin)]
    pilot_test = development.loc[development["as_of_month"].eq(pilot_origin)]
    pilot = []
    for model in ("Random Forest", "CatBoost"):
        for anchor in ("avg_players_last_month", "avg_players_3m"):
            row, *_ = residual_player_split(pilot_train, pilot_test, model, anchor, "forecast_residual_pilot", str(pilot_origin.date()))
            pilot.append(row)
    pilot_frame = pd.DataFrame(pilot)
    write_table(pilot_frame, directory, "player_residual_pilot")
    best = min(pilot, key=lambda row: row["test_mae_log"])
    model = best["model"].removesuffix(" residual")
    anchor = best["anchor"]
    print("Выбран остаточный прогноз по внутренней проверке:", model, anchor, flush=True)

    repeated = []
    for size in TEST_SIZES:
        for seed in SEEDS:
            i, j = next(GroupShuffleSplit(n_splits=1, test_size=size, random_state=seed).split(
                development, groups=development["steam_appid"]))
            train, test = development.iloc[i], development.iloc[j]
            assert set(train["steam_appid"]).isdisjoint(test["steam_appid"])
            row, *_ = residual_player_split(train, test, model, anchor, "group_holdout", f"{size}_{seed}", size, seed)
            repeated.append(row)
    rolling = []
    for origin in development["as_of_month"].drop_duplicates().sort_values().iloc[-7:-1:2]:
        train = development.loc[development["target_end_month"].le(origin)]
        test = development.loc[development["as_of_month"].eq(origin)]
        assert train["target_end_month"].max() <= test["as_of_month"].min()
        row, *_ = residual_player_split(train, test, model, anchor, "rolling_origin", str(origin.date()))
        rolling.append(row)
    assert development["target_end_month"].max() <= final["as_of_month"].min()
    row, predictions, estimator = residual_player_split(development, final, model, anchor, "future_test",
                                                        str(final_origin.date()), keep_model=True)
    feature_names = player_design(development.head(1), final.head(1))[0].columns
    importance = pd.DataFrame({"target": "target_avg_players_3m", "model": row["model"],
                               "feature": feature_names, "importance": estimator.feature_importances_})
    return {"pilot": pilot_frame, "repeated": pd.DataFrame(repeated), "rolling": pd.DataFrame(rolling),
            "final_metrics": pd.DataFrame([row]), "predictions": predictions, "importance": importance,
            "final": final[["steam_appid", "target_avg_players_3m"]]}


def integrate_residual_results(result, directory, output_directory):
    """Дополняет общие отчёты, сохраняя исходные модели и воспроизводимость повторного запуска."""
    def append_csv(name, additional):
        path = directory / f"{name}_2_4.csv"
        old = pd.read_csv(path)
        old = old.loc[~old["model"].str.endswith(" residual", na=False)]
        combined = pd.concat([old, additional], ignore_index=True)
        write_table(combined, directory, name)
        return combined

    append_csv("player_group_split_metrics", result["repeated"])
    rolling = append_csv("player_temporal_validation", result["rolling"])
    split_metrics = append_csv("regression_split_metrics", result["repeated"])
    metrics = ["mae", "rmse", "r2", "mae_log", "rmse_log", "r2_log"]
    write_table(repeated_summary(split_metrics, metrics), directory, "regression_summary")
    final_metrics = append_csv("final_model_metrics", result["final_metrics"])
    append_csv("feature_importance", result["importance"])
    selection = rolling.groupby("model").agg(
        periods=("split_id", "count"), validation_mae_log=("test_mae_log", "mean"),
        validation_r2_log=("test_r2_log", "mean"), validation_mae_raw=("test_mae", "mean"),
        validation_r2_raw=("test_r2", "mean"),
    ).reset_index().sort_values("validation_mae_log")
    selection["selected"] = selection["model"].eq(selection.iloc[0]["model"])
    write_table(selection, directory, "player_model_selection")

    predictions_path = output_directory / "regression_final_predictions_2_4.parquet"
    prior_predictions = pd.read_parquet(predictions_path)
    prior_predictions = prior_predictions.loc[~prior_predictions["model"].str.endswith(" residual")]
    final = result["final"]
    name = result["final_metrics"].iloc[0]["model"]
    extra = pd.DataFrame({"target": "target_avg_players_3m", "game_id": final["steam_appid"].astype(str),
                          "model": name, "observed": final["target_avg_players_3m"].to_numpy(),
                          "predicted": result["predictions"]})
    paired_rows = []
    for baseline in ("Previous 3 months", "Last month", "Ridge", "Random Forest", "CatBoost"):
        reference = prior_predictions.loc[prior_predictions["target"].eq("target_avg_players_3m")
                                          & prior_predictions["model"].eq(baseline), ["game_id", "observed", "predicted"]]
        paired = extra.merge(reference, on="game_id", suffixes=("_new", "_old"), validate="one_to_one")
        if len(paired) != len(extra) or not np.allclose(paired["observed_new"], paired["observed_old"]):
            raise ValueError(f"Не совпали наблюдения независимого теста для {baseline}")
        for metric in ("mae_log", "mae"):
            interval = bootstrap_difference(paired["observed_new"], paired["predicted_new"], paired["predicted_old"], metric)
            paired_rows.append({"target": "target_avg_players_3m", "model_1": name, "model_2": baseline, **interval})
    intervals_path = directory / "model_comparison_bootstrap_2_4.csv"
    intervals = pd.read_csv(intervals_path)
    intervals = intervals.loc[~intervals["model_1"].str.endswith(" residual", na=False)]
    write_table(pd.concat([intervals, pd.DataFrame(paired_rows)], ignore_index=True), directory, "model_comparison_bootstrap")
    pd.concat([prior_predictions, extra], ignore_index=True).to_parquet(predictions_path, index=False)
    return selection, final_metrics.loc[final_metrics["target"].eq("target_avg_players_3m")]
