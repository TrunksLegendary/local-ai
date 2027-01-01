# Notes test

Asks your assistant in Open WebUI a fixed set of questions and marks the replies. Run it before and after a change to see whether the change helped.

It shows how many answers were right, whether the search found the right file, how often the assistant made something up, and how long it took.

To run the same questions through the router instead, use `python -m assistant test` in the router folder.

## 1. Add the test note

Put `test-note.md` in your notes, and in the Knowledge collection attached to your model. The nine questions in `questions.toml` are about that note. Four of them have no answer in it, and the right reply to those is "I don't know".

Don't add anything else from this folder. The question files contain the answers.

## 2. Create an API key

In Open WebUI, switch on **API Keys** under Admin Settings, Authentication. Then create a key in your profile. The script asks for it each time and doesn't save it.

## 3. Run it

```powershell
python rag_test.py --check
python rag_test.py --repeat 3 --label "before"
```

`--check` only tests the setup. Repeating matters because the model doesn't always give the same answer.

The full report goes in `results`, with a comparison to the last run if it used the same questions.

| Option | Use |
|---|---|
| `--only backup-drive,two-facts` | Ask only these questions |
| `--timeout 300` | Wait longer before calling a reply stalled |
| `--model "name"` | Test another local model |

## Your own questions

Make a `my-questions.toml` in the same format as `questions.toml`. Git ignores it, along with `results`, because both can hold private details. Include a few questions your notes don't answer.

## Reading the results

| Result | What it usually means |
|---|---|
| Right file not found | The search missed it. Big textbooks can crowd out short notes |
| Right file found, wrong answer | The model or its instructions are the problem |
| Made something up | It answered a question your notes don't cover |
| Stalled | No full reply within three minutes |

Replies are marked by key words, so a right answer can be marked wrong. Read the report before you act on a surprising score. You can add another accepted spelling with `|`.

## If replies are slow

Open WebUI asks the model to rewrite your question before each search, and the model may think at length during that step. To turn it off, open Admin Settings, System Model, and add `think` set to `false` under System Model Parameters. Run the test again to compare.
