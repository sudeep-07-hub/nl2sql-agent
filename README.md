# nl2sql-agent

Eval-gated text-to-SQL agent over SQLite, measured on Spider 1.0 dev.

(Work in progress — results, method and failure analysis are filled in at Stage 5.)

## Layout

    src/nl2sql/       # package: llm adapter, catalog, linker, generator, executor, evaluator
    scripts/          # numbered stage scripts, run in order
    data/eval/        # frozen evaluation set (committed, small)
    data/raw/         # Spider 1.0 download (gitignored, re-fetchable)
    results/          # reports and traces produced by runs

## Reproduce

    # 1. fetch data (Kaggle CLI, ~875MB)
    kaggle datasets download -d jeromeblanchet/yale-universitys-spider-10-nlp-dataset \
      -p data/raw --unzip

    # 2. freeze the eval set
    python3 scripts/00_prepare_eval_set.py

    # 3. smoke-test the local model (Ollama, qwen3:4b)
    python3 scripts/01_smoke_llm.py

## Model

Local only: Ollama `qwen3:4b` at http://localhost:11434, temperature 0, seed 42,
thinking disabled, responses cached by prompt hash.

## Data attribution

Spider 1.0 (Yu et al., 2018), CC BY-SA 4.0. https://yale-lily.github.io/spider
