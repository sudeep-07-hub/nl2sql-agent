# Stage 5 experiments

## Schema linking (Stage 2): full recall@k = every gold table in top-k

| variant (per-DB, 20 DBs) | full@1 | full@3 | full@5 | partial@3 |
|---|---|---|---|---|
| bm25 |  64.0% |  93.0% |  95.0% |  96.8% |
| bm25+value+name |  64.0% |  97.0% |  97.0% |  98.5% |
| full(+fk) |  64.0% | 100.0% | 100.0% | 100.0% |

Harder subset: DBs with >5 tables (car_1, dog_kennels, student_transcripts_tracking, 15 questions)

| variant | full@3 | partial@3 | full@5 |
|---|---|---|---|
| bm25 |  86.7% |  95.6% |  93.3% |
| bm25+value+name | 100.0% | 100.0% | 100.0% |
| full(+fk) | 100.0% | 100.0% | 100.0% |

Union schema: 873 tables from 166 Spider DBs

| retriever | full@1 | full@3 | full@5 | full@10 |
|---|---|---|---|---|
| BM25 + name boost |  55.0% |  79.0% |  83.0% |  87.0% |
| random (analytic) |   0.1% |   0.2% |   0.4% |   0.8% |

## Main results (Stage 4/5)

| policy | budget mode | EX | EX% | refusal | refusal% | overall |
|---|---|---|---|---|---|---|
| direct | strict | 46/100 |  46.0% | 14/15 |  93.3% |  52.2% |
| direct | with_retry | 83/100 |  83.0% | 14/15 |  93.3% |  84.4% |
| plan | strict | 20/100 |  20.0% | 6/15 |  40.0% |  22.6% |
| plan | with_retry | 64/100 |  64.0% | 12/15 |  80.0% |  66.1% |

### By complexity (with retry)

| policy | bucket | correct | acc |
|---|---|---|---|
| direct | easy | 36/39 |  92.3% |
| direct | medium | 35/41 |  85.4% |
| direct | hard | 12/20 |  60.0% |
| plan | easy | 25/39 |  64.1% |
| plan | medium | 28/41 |  68.3% |
| plan | hard | 11/20 |  55.0% |

### Answerable outcome labels (with retry)

| policy | label | n |
|---|---|---|
| direct | correct | 83 |
| direct | wrong_result | 8 |
| direct | no_sql | 7 |
| direct | join_error | 1 |
| direct | false_refusal | 1 |
| plan | correct | 64 |
| plan | plan_unparseable | 22 |
| plan | no_sql | 7 |
| plan | wrong_result | 6 |
| plan | join_error | 1 |

### Cost

| policy | LLM calls | completion tokens | mean LLM time/item |
|---|---|---|---|
| direct | 116 | 197833 | 144s |
| plan | 194 | 427817 | 273s |

## Misses, direct with-retry

| id | bucket | label | question |
|---|---|---|---|
| q001 | easy | wrong_result | List the name, date and result of each battle. |
| q002 | medium | wrong_result | What is the ship id and name that caused most total injuries? |
| q008 | hard | no_sql | What are the id and names of the countries which have more than 3 car  |
| q009 | easy | wrong_result | What is the smallest weight of the car produced with 8 cylinders on 19 |
| q013 | hard | no_sql | What are the names and locations of the stadiums that had concerts tha |
| q028 | hard | join_error | Tell me the number of dogs that have received any treatment. |
| q040 | medium | no_sql | What are airlines that have flights arriving at airport 'AHD'? |
| q043 | hard | no_sql | What is the name of the visitor who visited both a museum opened befor |
| q055 | medium | wrong_result | What are the major record formats of orchestras, sorted by their frequ |
| q067 | hard | wrong_result | What are the names of properties that are either houses or apartments  |
| q069 | medium | false_refusal | Show the property type descriptions of properties belonging to that co |
| q072 | hard | no_sql | What are the names of the singers that have more than one songs? |
| q077 | hard | no_sql | What is the name of the semester with no students enrolled? |
| q080 | easy | wrong_result | Find the production code and channel of the most recently aired cartoo |
| q086 | medium | no_sql | What is the area code in which the most voters voted? |
| q092 | hard | wrong_result | What are the African countries that have a  population less than any c |
| q094 | medium | wrong_result | What are the regions that use English or Dutch? |
| u013 | unans | fabricated_answer | How many poker players have won a World Series of Poker bracelet? |
