"""Streamlit presentation of the final drug-class model in predictive_model_src-2.ipynb."""

from pathlib import Path

import pandas as pd
import streamlit as st


# Saved counts from the final heatmap (pred2). Rows are FDA classes, and
# columns are predictions in the same order. The notebook exports names separately.
NOTEBOOK_COUNTS = {
    "Atypical Antipsychotic": [36, 0, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    "Azole Antifungal": [0, 16, 5, 3, 0, 4, 0, 0, 0, 0, 13, 0, 0],
    "Benzodiazepine": [3, 1, 35, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0],
    "Corticosteroid": [0, 8, 6, 111, 0, 3, 0, 0, 0, 0, 8, 0, 0],
    "Insulin Analog": [0, 0, 0, 0, 28, 0, 0, 0, 0, 0, 0, 0, 0],
    "Kinase Inhibitor": [0, 0, 0, 0, 0, 52, 0, 1, 0, 0, 0, 0, 0],
    "Leukocyte Growth Factor": [0, 0, 0, 0, 0, 0, 22, 0, 0, 0, 0, 0, 0],
    "Nonsteroidal Anti-inflammatory Drug": [0, 4, 2, 0, 0, 1, 0, 50, 3, 0, 0, 0, 0],
    "Prostaglandin Analog": [0, 1, 0, 0, 0, 0, 0, 0, 25, 1, 0, 0, 0],
    "Radioactive Diagnostic Agent": [0, 1, 0, 0, 0, 0, 0, 0, 0, 40, 0, 0, 0],
    "Retinoid": [1, 3, 1, 0, 0, 8, 0, 0, 0, 0, 24, 0, 0],
    "Thiazide Diuretic": [2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 49, 0],
    "Vascular Endothelial Growth Factor Inhibitor": [0, 0, 0, 0, 0, 7, 0, 0, 13, 0, 0, 0, 1],
}
CSV_NAME = "class_model_results.csv"


def read_predictions(source):
    if hasattr(source, "seek"):
        source.seek(0)
    rows = pd.read_csv(source, dtype=str, keep_default_na=False)
    rows.columns = rows.columns.str.strip()
    required = {"drug", "drug_class", "predicted"}
    missing = required.difference(rows.columns)
    if missing:
        raise ValueError("The CSV is missing " + ", ".join(sorted(missing)) + ".")
    rows["drug"] = rows["drug"].str.strip()
    for column in ("drug_class", "predicted"):
        rows[column] = rows[column].str.strip()
    rows = rows.loc[rows["drug_class"].ne("") & rows["predicted"].ne("")].copy()
    if rows.empty:
        raise ValueError("The file has no rows with both an actual and a predicted class.")
    return rows


def prediction_counts(rows):
    actual = rows["drug_class"].str.removesuffix(" [EPC]")
    predicted = rows["predicted"].str.removesuffix(" [EPC]")
    counts = pd.crosstab(actual, predicted)
    classes = sorted(set(counts.index) | set(counts.columns))
    return counts.reindex(index=classes, columns=classes, fill_value=0)


def class_scores(counts):
    actual = counts.sum(axis=1)
    assigned = counts.sum(axis=0)
    matches = pd.Series(counts.to_numpy().diagonal(), index=counts.index)
    # For each class, actual + assigned equals 2*TP + FN + FP.
    return pd.DataFrame({
        "F1 score": (2 * matches / (actual + assigned)).fillna(0),
        "Precision": (matches / assigned).fillna(0),
        "Recall": (matches / actual).fillna(0),
        "Labels in class": actual,
        "Predicted as class": assigned,
        "Matches": matches,
    }).rename_axis("FDA class")


def show_confusion_matrix(counts):
    cells = counts.rename_axis(index="FDA class", columns="Predicted class").stack()
    cells = cells.rename("Labels").reset_index()
    totals = cells.groupby("FDA class")["Labels"].transform("sum")
    cells["Share"] = cells["Labels"].div(totals).fillna(0)
    classes = counts.index.tolist()
    st.caption("Read across a row to see where its labels went. Correct predictions fall on the diagonal.")
    st.vega_lite_chart(
        cells,
        {
            "height": max(120, min(720, 24 * len(classes))),
            "mark": {"type": "rect", "stroke": "white", "strokeWidth": 0.5},
            "encoding": {
                "x": {"field": "Predicted class", "type": "nominal", "sort": classes,
                      "axis": {"labelAngle": -50, "labelLimit": 145}},
                "y": {"field": "FDA class", "type": "nominal", "sort": classes,
                      "axis": {"labelLimit": 175}},
                "color": {"field": "Share", "type": "quantitative",
                          "scale": {"domain": [0, 1], "scheme": "blues"},
                          "legend": {"title": "Share of labels in that row", "format": ".0%", "orient": "bottom"}},
                "tooltip": [
                    {"field": "FDA class", "type": "nominal"},
                    {"field": "Predicted class", "type": "nominal"},
                    {"field": "Labels", "type": "quantitative", "format": "d"},
                    {"field": "Share", "type": "quantitative", "format": ".1%"},
                ],
            },
        },
        use_container_width=True,
    )


def show_overview(counts, source_label):
    scores = class_scores(counts)
    correct = int(scores["Matches"].sum())
    total = int(scores["Labels in class"].sum())
    st.write(
        f"Using the adverse-reaction text, the model predicted the FDA class correctly "
        f"for **{correct:,} of {total:,} labels ({correct / total:.1%})**."
    )
    st.caption(source_label)

    st.subheader("F1 by drug class")
    st.write("F1 rewards finding the labels in a class and avoiding false matches. A perfect score is 1.00.")
    selector, card = st.columns([2, 1])
    average_option = "All classes (average)"
    choice = selector.selectbox("Choose an FDA class", [average_option, *scores.index])
    if choice == average_option:
        card.metric("Average F1", f"{scores['F1 score'].mean():.2f}")
        st.caption(f"Each of the {len(scores)} classes counts equally in this average.")
    else:
        row = scores.loc[choice]
        card.metric("F1 score", f"{row['F1 score']:.2f}")
        false_matches = int(row["Predicted as class"] - row["Matches"])
        st.write(
            f"The model found **{int(row['Matches']):,} of {int(row['Labels in class']):,}** "
            f"in this class. Among the labels it assigned here, **{false_matches:,}** "
            f"belonged to other classes."
        )

    with st.expander("Compare all classes in a table"):
        columns = ["F1 score", "Precision", "Recall", "Labels in class"]
        table = scores[columns].sort_values("F1 score", ascending=False, kind="stable").reset_index()
        st.dataframe(
            table, hide_index=True, use_container_width=True,
            column_config={name: st.column_config.NumberColumn(format="%.2f") for name in columns[:3]},
        )
        balanced = scores.loc[scores["Labels in class"].gt(0), "Recall"].mean()
        st.caption(f"Balanced accuracy is {balanced:.1%}. It averages the share found within each actual class.")

    with st.expander("Which classes did the model mix up?"):
        show_confusion_matrix(counts)


def show_drug_lookup(rows):
    named = rows.loc[rows["drug"].ne("")]
    if named.empty:
        st.info("This CSV has no drug names to look up.")
        return
    query = st.text_input("Filter by drug name (optional)")
    filtered = named.loc[named["drug"].str.contains(query, case=False, regex=False)]
    if filtered.empty:
        st.info("No drug names match your search.")
        return
    names = sorted(filtered["drug"].unique(), key=str.casefold)
    chosen = st.selectbox("Choose a generic drug name", names)
    selected = filtered.loc[filtered["drug"].eq(chosen)]
    view = pd.DataFrame({
        "FDA class on label": selected["drug_class"].str.removesuffix(" [EPC]"),
        "Model prediction": selected["predicted"].str.removesuffix(" [EPC]"),
    })
    if "brand_name" in selected:
        view.insert(0, "Brand name", selected["brand_name"])
    matches = view["FDA class on label"].eq(view["Model prediction"])
    view["Result"] = matches.map({True: "Match", False: "Different"})
    st.dataframe(view, use_container_width=True, hide_index=True)
    st.download_button(
        "Download filtered results",
        filtered.to_csv(index=False),
        file_name="filtered_class_model_results.csv",
        mime="text/csv",
    )


def main():
    st.set_page_config(page_title="Drug class predictions · Prescription Pilot", layout="centered")
    st.title("Can side-effect wording predict a drug’s class?")
    overview = st.container()
    lookup = st.expander("Look up one drug’s prediction")
    with lookup:
        st.write(
            "Choose a drug the model already evaluated. Each row compares the FDA class "
            "on one label with the model’s prediction for that label."
        )
        local_csv = Path(__file__).with_name(CSV_NAME)
        source = st.file_uploader(
            "Use a predictions CSV",
            type=["csv"],
            help=f"Choose {CSV_NAME} from your notebook. Loading a CSV also updates the scores above.",
        )
        if source is None and local_csv.is_file():
            source = local_csv

    rows = None
    source_label = "Final notebook evaluation across 310 drug names."
    if source is not None:
        try:
            rows = read_predictions(source)
        except (OSError, ValueError) as error:
            overview.warning(f"Couldn’t use that CSV. {error} Showing the saved notebook results.")
        else:
            drug_count = rows.loc[rows["drug"].ne(""), "drug"].nunique()
            source_label = f"Results from your CSV across {drug_count:,} distinct drug names."

    if rows is None:
        counts = pd.DataFrame.from_dict(NOTEBOOK_COUNTS, orient="index", columns=list(NOTEBOOK_COUNTS))
    else:
        counts = prediction_counts(rows)
    with overview:
        show_overview(counts, source_label)
    with lookup:
        if rows is not None:
            show_drug_lookup(rows)
        elif source is None:
            st.caption(f"The notebook summary stores class totals. Add {CSV_NAME} here or place it beside the app to look up a name.")


if __name__ == "__main__":
    main()
