import os
import re
import math
import random
from collections import Counter
from dataclasses import dataclass
from typing import Dict, List, Tuple, Optional

import numpy
import pandas

from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import accuracy_score, classification_report
from sklearn.model_selection import train_test_split

from qiskit import QuantumCircuit


ROOT_DIR = "."
RANDOM_SEED = 42
NORMALIZE_LABELS = True
TEST_SIZE = 0.3
INSERTS_PER_QUBIT = 2
INCLUDE_TRANSPILED = True
COMMON_GATES = [
    "h", "x", "y", "z", "s", "sdg", "t", "tdg",
    "rx", "ry", "rz", "p", "u", "u1", "u2", "u3",
    "cx", "cz", "swap", "ccx"
]


random.seed(RANDOM_SEED)
numpy.random.seed(RANDOM_SEED)


def get_gate_counts(circuit: QuantumCircuit) -> Counter:
    counts = Counter()
    for item in circuit.data:
        instruction = item.operation
        counts[instruction.name] += 1
    return counts


def circuit_depth_safe(circuit: QuantumCircuit) -> int:
    try:
        return int(circuit.depth())
    except Exception:
        return -1


def normalize_label(raw_label: str) -> str:
    """
    qft_n18 -> qft
    bv_n70  -> bv
    swap_test_n83 -> swap_test
    """
    return re.sub(r"_n\d+$", "", raw_label)


def get_label_from_parent(path: str, normalize: bool = True) -> str:
    raw_label = os.path.basename(os.path.dirname(path))
    return normalize_label(raw_label) if normalize else raw_label


def load_qasm_circuit(path: str) -> QuantumCircuit:
    return QuantumCircuit.from_qasm_file(path)


def should_use_file(filename: str) -> bool:
    if not filename.endswith(".qasm"):
        return False
    if not INCLUDE_TRANSPILED and filename.endswith("_transpiled.qasm"):
        return False
    return True

def extract_features(circuit: QuantumCircuit) -> Dict[str, float]:
    counts = get_gate_counts(circuit)

    total_gates = len(circuit.data)
    num_1q = 0
    num_2q = 0
    num_3q_plus = 0
    num_measure = 0
    num_barrier = 0
    num_resets = 0

    for item in circuit.data:
        instruction = item.operation
        qubits = item.qubits

        number_of_qubits = len(qubits)

        if instruction.name == "measure":
            num_measure += 1
        elif instruction.name == "barrier":
            num_barrier += 1
        elif instruction.name == "reset":
            num_resets += 1

        if number_of_qubits == 1:
            num_1q += 1
        elif number_of_qubits == 2:
            num_2q += 1
        elif number_of_qubits >= 3:
            num_3q_plus += 1

    features = {
        "num_qubits": float(circuit.num_qubits),
        "num_clbits": float(circuit.num_clbits),
        "depth": float(circuit_depth_safe(circuit)),
        "total_gates": float(total_gates),
        "num_1q_gates": float(num_1q),
        "num_2q_gates": float(num_2q),
        "num_3q_plus_gates": float(num_3q_plus),
        "num_measure": float(num_measure),
        "num_barrier": float(num_barrier),
        "num_reset": float(num_resets),
    }

    # Raw counts for common gates
    for gate in COMMON_GATES:
        features[f"count_{gate}"] = float(counts.get(gate, 0))

    # Normalized frequencies
    denominator = max(total_gates, 1)
    for gate in COMMON_GATES:
        features[f"ratio_{gate}"] = counts.get(gate, 0) / denominator

    return features


@dataclass
class SkipRecord:
    file: str
    reason: str


def build_dataset(
    root_dir: str,
    normalize_labels: bool = True
) -> Tuple[pandas.DataFrame, List[SkipRecord]]:
    rows: List[Dict[str, object]] = []
    skipped: List[SkipRecord] = []

    for dirpath, _, filenames in os.walk(root_dir):
        for filename in filenames:
            if not should_use_file(filename):
                continue

            path = os.path.join(dirpath, filename)
            label = get_label_from_parent(path, normalize=normalize_labels)

            try:
                qc = load_qasm_circuit(path)
                feat = extract_features(qc)
                feat["label"] = label
                feat["file"] = path
                rows.append(feat)
            except Exception as e:
                skipped.append(SkipRecord(file=path, reason=str(e)))
                print(f"Skipping {path}: {e}")

    dataframe = pandas.DataFrame(rows)
    return dataframe, skipped


def insert_identity_pair(qc: QuantumCircuit, qubit_index: int) -> None:
    choice = random.choice(["xx", "hh", "zz", "ssdg", "ttdg", "rz_pair"])

    if choice == "xx":
        qc.x(qubit_index)
        qc.x(qubit_index)
    elif choice == "hh":
        qc.h(qubit_index)
        qc.h(qubit_index)
    elif choice == "zz":
        qc.z(qubit_index)
        qc.z(qubit_index)
    elif choice == "ssdg":
        qc.s(qubit_index)
        qc.sdg(qubit_index)
    elif choice == "ttdg":
        qc.t(qubit_index)
        qc.tdg(qubit_index)
    elif choice == "rz_pair":
        theta = random.uniform(-math.pi, math.pi)
        qc.rz(theta, qubit_index)
        qc.rz(-theta, qubit_index)


def obfuscate_circuit(circuit: QuantumCircuit, inserts_per_qubit: int = 1) -> QuantumCircuit:
    new_qc = QuantumCircuit(circuit.num_qubits, circuit.num_clbits)

    # Copying original instructions using current Qiskit API
    for item in circuit.data:
        instructions = item.operation
        qargs = item.qubits
        cargs = item.clbits
        new_qc.append(instructions, qargs, cargs)

    # Appending identity-equivalent obfuscation
    for q in range(circuit.num_qubits):
        for _ in range(inserts_per_qubit):
            insert_identity_pair(new_qc, q)

    return new_qc


def build_obfuscated_test_set(
    test_df: pandas.DataFrame,
    inserts_per_qubit: int = 1
) -> Tuple[pandas.DataFrame, List[SkipRecord]]:
    rows: List[Dict[str, object]] = []
    skipped: List[SkipRecord] = []

    for _, row in test_df.iterrows():
        path = row["file"]
        label = row["label"]

        try:
            qc = load_qasm_circuit(path)
            obf_qc = obfuscate_circuit(qc, inserts_per_qubit=inserts_per_qubit)
            feat = extract_features(obf_qc)
            feat["label"] = label
            feat["file"] = path
            rows.append(feat)
        except Exception as e:
            skipped.append(SkipRecord(file=path, reason=str(e)))
            print(f"Skipping obfuscation for {path}: {e}")

    dataframe = pandas.DataFrame(rows)
    if dataframe.empty:
        raise RuntimeError("Obfuscated test set is empty.")
    return dataframe, skipped


def save_skip_records(skipped: List[SkipRecord], filename: str) -> None:
    if not skipped:
        pandas.DataFrame(columns=["file", "reason"]).to_csv(filename, index=False)
        return
    pandas.DataFrame([{"file": s.file, "reason": s.reason} for s in skipped]).to_csv(filename, index=False)


def filter_classes(dataframe: pandas.DataFrame, min_count: int = 2) -> Tuple[pandas.DataFrame, pandas.Series]:
    label_counts = dataframe["label"].value_counts()
    removed = label_counts[label_counts < min_count]
    kept_labels = label_counts[label_counts >= min_count].index
    filtered = dataframe[dataframe["label"].isin(kept_labels)].copy()
    if len(removed) > 0:
        print("\nDropping classes with fewer than 2 samples:")
        print(removed)
    if filtered.empty:
        raise RuntimeError("No data left after dropping singleton classes.")
    print("\nFiltered dataset size:", len(filtered))
    print("Filtered class counts:")
    print(filtered["label"].value_counts())

    return filtered


def get_feature_columns(dataframe: pandas.DataFrame) -> List[str]:
    return [c for c in dataframe.columns if c not in ("label", "file")]


def train_classifier(
    train_df: pandas.DataFrame,
    random_seed: int = RANDOM_SEED
) -> Tuple[RandomForestClassifier, pandas.Series]:
    feature_cols = get_feature_columns(train_df)
    X_train = train_df[feature_cols].values
    y_train = train_df["label"].values

    clf = RandomForestClassifier(
        n_estimators=300,
        random_state=random_seed,
        class_weight="balanced"
    )
    clf.fit(X_train, y_train)

    importances = pandas.Series(clf.feature_importances_, index=feature_cols).sort_values(ascending=False)
    return clf, importances


def evaluate_classifier(
    clf: RandomForestClassifier,
    dataframe: pandas.DataFrame
) -> Tuple[float, str]:
    feature_cols = get_feature_columns(dataframe)
    X = dataframe[feature_cols].values
    y_true = dataframe["label"].values

    y_pred = clf.predict(X)
    acc = accuracy_score(y_true, y_pred)
    report = classification_report(y_true, y_pred, zero_division=0)
    return acc, report


def main() -> None:
    print("Building dataset...")
    dataframe, skipped = build_dataset(ROOT_DIR, normalize_labels=NORMALIZE_LABELS)

    if dataframe.empty:
        raise RuntimeError("No circuits were successfully parsed. Check ROOT_DIR and parser compatibility.")

    print("\nInitial dataset size:", len(dataframe))
    print("Initial class counts:")
    print(dataframe["label"].value_counts())

    # Removing classes too small for stratified split
    filtered_dataframe = filter_classes(dataframe, min_count=2)

    # Train/test split
    train_df, test_df = train_test_split(
        filtered_dataframe,
        test_size=TEST_SIZE,
        random_state=RANDOM_SEED,
        stratify=filtered_dataframe["label"]
    )

    print(f"\nTrain size: {len(train_df)}")
    print(f"Test size:  {len(test_df)}")

    # Training on original train set
    clf, importances = train_classifier(train_df, RANDOM_SEED)

    # Evaluating on original test set
    base_accuracy, base_report = evaluate_classifier(clf, test_df)

    print("\n=== Baseline performance on original test circuits ===")
    print(f"Accuracy: {base_accuracy:.4f}")
    print(base_report)

    print("\nTop 10 most important features:")
    print(importances.head(10))

    # Obfuscating only the test set
    print("\nBuilding obfuscated test set...")
    obf_test_df, skipped_obf = build_obfuscated_test_set(
        test_df,
        inserts_per_qubit=INSERTS_PER_QUBIT
    )

    obf_accuracy, obf_report = evaluate_classifier(clf, obf_test_df)

    print("\n=== Performance on obfuscated test circuits ===")
    print(f"Accuracy: {obf_accuracy:.4f}")
    print(obf_report)

    accuracy_drop = base_accuracy - obf_accuracy
    print(f"\nAccuracy drop: {accuracy_drop:.4f}")

    # Saving outputs
    dataframe.to_csv("qasmb_dataset_features.csv", index=False)
    obf_test_df.to_csv("qasmb_obfuscated_test_features.csv", index=False)

    pandas.DataFrame({
        "metric": ["baseline_accuracy", "obfuscated_accuracy", "accuracy_drop"],
        "value": [base_accuracy, obf_accuracy, accuracy_drop]
    }).to_csv("results_summary.csv", index=False)

    importances.head(20).rename("importance").to_csv("feature_importances_top20.csv")

    save_skip_records(skipped, "skipped_files_parse.csv")
    save_skip_records(skipped_obf, "skipped_files_obfuscation.csv")

    print("\nSaved outputs:")
    print("- qasmb_dataset_features.csv")
    print("- qasmb_obfuscated_test_features.csv")
    print("- results_summary.csv")
    print("- feature_importances_top20.csv")
    print("- skipped_files_parse.csv")
    print("- skipped_files_obfuscation.csv")


main()
