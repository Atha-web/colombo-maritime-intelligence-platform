"""Optional offline XGBoost ETA training starter.

Input CSV columns required:
  distance_to_colombo_nm, speed_knots, course_deg, vessel_type_code,
  draft_m, port_congestion_index, wind_speed_ms, actual_remaining_hours

Do not train with synthetic/demo rows. Use permissioned AIS and verified actual
arrival timestamps, grouped by voyage so that one voyage cannot leak across splits.
"""
from pathlib import Path
import argparse
import joblib
import pandas as pd
from sklearn.metrics import mean_absolute_error, mean_squared_error
from sklearn.model_selection import GroupShuffleSplit
from xgboost import XGBRegressor

FEATURES = [
    "distance_to_colombo_nm", "speed_knots", "course_deg", "vessel_type_code",
    "draft_m", "port_congestion_index", "wind_speed_ms",
]
TARGET = "actual_remaining_hours"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--model-out", type=Path, default=Path("eta_xgb.json"))
    parser.add_argument("--group-column", default="voyage_id")
    args = parser.parse_args()

    df = pd.read_csv(args.dataset).dropna(subset=FEATURES + [TARGET, args.group_column])
    if len(df) < 100:
        raise SystemExit("At least 100 clean rows are required for this training starter; more is strongly recommended.")
    split = GroupShuffleSplit(n_splits=1, test_size=0.2, random_state=42)
    train_idx, test_idx = next(split.split(df, groups=df[args.group_column]))
    train, test = df.iloc[train_idx], df.iloc[test_idx]

    model = XGBRegressor(
        n_estimators=500, max_depth=5, learning_rate=0.035,
        subsample=0.85, colsample_bytree=0.85,
        objective="reg:squarederror", random_state=42,
    )
    model.fit(train[FEATURES], train[TARGET], eval_set=[(test[FEATURES], test[TARGET])], verbose=False)
    pred = model.predict(test[FEATURES])
    mae = mean_absolute_error(test[TARGET], pred)
    rmse = mean_squared_error(test[TARGET], pred) ** 0.5
    model.save_model(args.model_out)
    joblib.dump({"features": FEATURES, "model_version": "eta-xgb-v0.1"}, args.model_out.with_suffix(".metadata.joblib"))
    print(f"Rows: train={len(train)} test={len(test)}")
    print(f"MAE hours: {mae:.3f}; RMSE hours: {rmse:.3f}")
    print(f"Saved model: {args.model_out}")


if __name__ == "__main__":
    main()
