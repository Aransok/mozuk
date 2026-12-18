"""Strict decision miner. The 20 rows Doan labelled y/n on 2026-12-06, rebuilt as synthetic messages of the same shape
(real chat text never goes into git): every y row must be mined, no n row may be."""
import pytest

from mozuk.decisions import mine_doc

A, U = "assistant", "user"
CAI, CODE = "claude-ai", "code"

# (row, source, label, [(role, text), ...]): the message under test is the one marked by LAST_ASSISTANT/USER below
ROWS = [
    (1, CAI, "n", [(A, "Here is the layout. I'll create both the template and the associated CSS. We'll use a class-based structure so the styles only touch this page.")]),
    (2, CAI, "n", [(U, "so i need to generate company dna the idea is we get the company name on login and we will use the emails of every user for the sections")]),
    (3, CAI, "n", [(A, "Good idea, let's use the waiting time well. The Problem Solving test is usually abstract reasoning."), (U, "ok")]),
    (4, CAI, "n", [(A, "There is reason for cautious optimism. Want to keep going with a couple more practice questions while it climbs?")]),
    (5, CAI, "n", [(A, "Scheduled tasks run in the cloud on your plan, keep going with your laptop closed, and each run has its own history.")]),
    (6, CODE, "n", [(U, "god dang it so we cant do anything u say ? Can we at least i gave u the apps that we will use u said use mssql")]),
    (7, CAI, "y", [(A, "Research was thin (sites blocked for the scouts), so I'm going with the strongest signal from what came back: tab and clipboard tools.")]),
    (8, CODE, "n", [(A, "Paste me what step 1 says. If eli doesn't have write rights, the copy will say access denied. Then we'll use the admin share instead.")]),
    (9, CAI, "n", [(A, "It only asks questions if it can't figure things out itself, and here it decided to run your tests to find a failing one.")]),
    (10, CODE, "y", [(A, "Officially it needs Windows Server, and the old build used a workaround for it, which we decided to drop. The icon is the clean version.")]),
    (11, CAI, "y", [(A, "Going with the WoW tooltip. I'll build it into your profile repo now.")]),
    (12, CODE, "y", [(A, "Unassigning those without deleting anything. Going with local AI generation. First, checking what the setup can run on this machine.")]),
    (13, CODE, "y", [(A, "Going with the plan I named: stop auto-skinning meshes and rebuild on a clean base rig. First I'll check what rigs are on disk.")]),
    (14, CODE, "n", [(U, "sooo ive added some tires that we will use them the problem is we gonna need real images look at the docs folder")]),
    (15, CAI, "n", [(A, "Bring the charger too. If the warranty is already over, tell me and we'll go with a replacement battery.")]),
    (16, CODE, "y", [(A, "Missing before Phase 1 code:\n\n1. **Your Phase 0 approval** of docs/research.md. No main code until you say yes.\n"
                       "2. **Open questions:** is the office PC always on?\n3. **Type decisions:** person docs go to a folder per person."),
                      (U, "1 yes go on . 2 try to make it fully ocr first and we will use the one drive whatever 3. yes it can be like that for person")]),
    (17, CAI, "n", [(A, "In my test the model found the function in about 1 second. If the model can't load, it says meaning search is off and keeps going with word search only.")]),
    (18, CODE, "y", [(A, "Right, the open fork is what makes the depth. Asking with the two options. Going with drawing only: one shared root above all branch heads.")]),
    (19, CODE, "n", [(U, "ниво управител нали ако е от твоя обект му пиша може ли отпуска и му показва малка форма и така")]),
    (20, CODE, "y", [(A, "Going with the thing you complained about most: real Paladin mechanics and talents. Reading the combat hooks first.")]),
]


def _mine(source, turns):
    return mine_doc(source, [{"line": i, "role": r, "text": t} for i, (r, t) in enumerate(turns, 1)])


@pytest.mark.parametrize("row,source,label,turns", ROWS, ids=[f"row{r[0]}-{r[2]}" for r in ROWS])
def test_labelled_rows(row, source, label, turns):
    got = _mine(source, turns)
    assert bool(got) == (label == "y"), got


def test_conditionals_and_questions_are_rejected():
    for t in ("If it works, we decided to drop the old path.", "Maybe we decided to go.", "We could go with it.",
              "Should we go with SQLite?", "Want me to go with it?", "Going with SQLite, ok?"):
        assert _mine(CODE, [(A, t)]) == [], t


def test_strong_phrases_and_verbs():
    for t in ("We decided to drop the cache.", "I'm going with option B.", "We turned the router hook off.",
              "We approved the plan.", "We removed the old queue.", "Решихме да ползваме SQLite."):
        assert len(_mine(CODE, [(A, t)])) == 1, t
    # an assistant's own edit is narration; "we" and the user's own "I" are decisions
    assert _mine(CODE, [(A, "I removed the unused import.")]) == []
    assert len(_mine(CODE, [(U, "I turned the router hook off.")])) == 1
    assert _mine(CODE, [(A, "Done: the router hook is removed.")]) == []  # passive status, not mined


def test_claude_ai_suggestion_counts_only_when_confirmed():
    sug = (A, "Let's go with SQLite and FTS5 for the search.")
    for ok in ("y", "Yes", "ok", "do it", "go", "Yes please"):
        assert len(_mine(CAI, [sug, (U, ok)])) == 1, ok
    assert _mine(CAI, [sug, (U, "hmm not sure")]) == []
    assert _mine(CAI, [sug]) == []
    assert len(_mine(CODE, [sug])) == 1  # only claude.ai assistants need the confirmation


def test_user_y_answers_pair_with_the_numbered_question():
    ask = (A, "Questions: 1. Turn the router hook off? (y/n) 2. Use SQLite for the index? (y/n)")
    got = _mine(CODE, [ask, (U, "1. y. Turn the router hook off and unload the embedder after it.")])
    assert [g[3] for g in got] == ["Approved: Turn the router hook off"] and got[0][1] == U
    assert "[question] Turn the router hook off" in got[0][4]
    both = _mine(CODE, [ask, (U, "1 y 2 yes")])
    assert [g[3] for g in both] == ["Approved: Turn the router hook off", "Approved: Use SQLite for the index"]
    assert [g[3] for g in _mine(CODE, [ask, (U, "1 n 2 y")])] == ["Declined: Turn the router hook off",
                                                                 "Approved: Use SQLite for the index"]
    assert _mine(CODE, [(A, "Should I add the dark mode toggle?"), (U, "no")]) == []  # a lone "no" is too vague


def test_recall_set_shapes():
    """The 2026-12-06 recall set: pasted answers, declined offers, user rules and change statements are found."""
    ask = (A, "Questions: 1. Turn the router hook off? (y/n) 2. Exclude scripted sessions from scoring? (y/n)")
    pasted = _mine(CODE, [ask, (U, "<pasted_content id=\"be9a\">\n1. y. Turn the router hook off and unload the embedder.")])
    assert [g[3] for g in pasted] == ["Approved: Turn the router hook off"]
    offer = (A, "Worth adding:\n6. zizmor + pinact: a safety check for workflows.\n7. Sandbox: a setting that locks Bash in a box.")
    assert [g[3] for g in _mine(CAI, [offer, (U, "6 yes 7 no we dont need")])] == [
        "Approved: zizmor + pinact: a safety check for workflows.", "Declined: Sandbox: a setting that locks Bash in a box."]
    for t in ("Change forge-ship: never push without asking me.", "- Never route design, security or AI work to Fable.",
              "Never remove or weaken a test to make the suite pass."):
        assert len(_mine(CODE, [(U, t)])) == 1, t
    assert _mine(CAI, [(U, "Always prioritize:")]) == []  # a prompt template header
    assert _mine(CODE, [(A, "Never mind, it works.")]) == []  # rules count from the user only
    assert len(_mine(CAI, [(A, "Ember moved from Unity to Three.js, so the web game is the real Ember now.")])) == 1
    for t in ("Lighter now: the backgrounds moved from near-black to a mid slate.", "I moved the helper from Utils to Core.",
              "Moved from statistical noise to narrative insight.", "Switching from the fixed 8h to a per-shift table."):
        assert _mine(CODE, [(A, t)]) == [], t


def test_lone_y_needs_exactly_one_question():
    one = (A, "I fixed the bug. Should I add the dark mode toggle?")
    assert [g[3] for g in _mine(CODE, [one, (U, "yes")])] == ["Approved: Should I add the dark mode toggle"]
    assert _mine(CODE, [(A, "Should I deploy? Should I push?"), (U, "yes")]) == []  # which one?
    assert _mine(CODE, [(A, "Open the page at /x?sky=night to check."), (U, "yes it looks good")]) == []  # "?" in a URL
    assert _mine(CODE, [one, (U, "no do not")]) == []


# Day 2 (2026-12-06): Doan's 62 labels on the strict miner's rows, rebuilt as synthetic messages of the same shape.
# Routine approvals (push, commit, deploy, run, restart, log in, list, copy, send, apply, write the spec) are not decisions.
def _qa(q, a="yes"):
    return [(A, q), (U, a)]


ROWS2 = [
    (1, CAI, "n", _qa("Which method would work best for your situation?", "yes but when i click edit i can only edit the path")),
    (2, CAI, "n", [(A, "Build history from clean emails (no duplicates since we removed quoted text).")]),
    (3, CAI, "n", _qa("Given the restore is mid-way, want to wait it out, or just do this on your phone now?", "Yes but I need a camera")),
    (4, CAI, "n", _qa("Want to keep going with more practice questions, or take a break?", "Yes")),
    (5, CAI, "n", _qa("Want me to send this now via Gmail as a reply to his message?", "Yes")),
    (6, CAI, "n", [(U, "Q: Do you see sites listed as allowed? A: I disabled notifications for most sites.")]),
    (7, CAI, "n", _qa("Want me to sketch the logging structure, what fields you'd track per trade?", "Yes but how will we train it")),
    (8, CAI, "n", _qa("Want me to make that?", "Yes but we are reworking it")),
    (9, CAI, "y", _qa("Want me to also package it as a skill, so it kicks in on its own in any new project?", "yes")),
    (10, CAI, "n", _qa("Want me to open it, or continue with the product page I offered back then?", "Yes so make that redesign")),
    (11, CAI, "y", _qa("Want me to attach it to daily-builds now so tonight's run uses the swarm?", "Yes")),
    (12, CAI, "y", [(A, "Research was thin, so I'm going with the strongest signal: tab and clipboard tools.")]),
    (13, CODE, "y", [(A, "The old build used a workaround for it, which we decided to drop.")]),
    (14, CAI, "n", [(A, "You judged the design, and I decided the other three from data.")]),
    (15, CAI, "n", _qa("Want me to apply all of this?", "yes")),
    (16, CAI, "y", [(A, "Going with the WoW tooltip. I'll build it into your profile repo now.")]),
    (17, CODE, "y", _qa("Want me to build it as v2.5?", "yes")),
    (18, CAI, "n", _qa("Should I write the documents as printable pages, or update the mockup first?", "yes but add gameplay")),
    (19, CAI, "y", _qa("Do you want to allow push access to claude-playbook?", "yes")),
    (20, CODE, "y", [(A, "I can unassign those without deleting anything. Going with local AI generation.")]),
    (21, CODE, "n", _qa("Should I commit and push this change to GitHub?", "]yes")),
    (22, CODE, "y", [(A, "Going with the plan I named: stop auto-skinning meshes and rebuild on a clean base rig.")]),
    (23, CODE, "n", _qa("Want me to list the 7 names (names only, no employee data)?", "yes do")),
    (24, CODE, "y", _qa("Want me to build the watchdog that restarts Docker and the app if they die between reboots?", "yes")),
    (25, CODE, "n", _qa("Do you approve a restart of the VM now?", "yes but it was not working")),
    (26, CODE, "n", [(A, "Paste fails because we turned Enhanced Session off a few steps ago.")]),
    (27, CODE, "n", _qa("Want me to start the data migration next, or wire the deploy first?", "yes i thought its working")),
    (28, CODE, "n", _qa("Should I run that import now?", "yes import everything")),
    (29, CODE, "n", _qa("Do you want me to delete the 101 unsent rows from the outbox?", "yes")),
    (30, CODE, "y", _qa("Want me to turn SMTP off on the server now so nothing else goes out?", "yes turn off for now")),
    (31, CODE, "n", _qa("I need one answer before I restart it: what is the short about?", "yes i want them separate")),
    (32, CODE, "n", _qa("Do you want to go ahead?", "yes")),
    (33, CAI, "n", _qa("One more thing first: did the RAM click in properly?", "Yes I even started it")),
    (34, CODE, "n", _qa("Want me to commit and push to deploy it?", "yes")),
    (35, CODE, "n", _qa("Want me to commit and push so it deploys?", "yes")),
    (36, CODE, "y", [(A, "Missing:\n1. **Your Phase 0 approval** of docs/research.md. No main code until you say yes.\n2. Is the PC always on?"),
                     (U, "1 yes go on")]),
    (37, CODE, "y", [(A, "Missing:\n1. Answers to questions.\n2. Is the PC on?\n3. **Type decisions:** person docs go to a folder per person."),
                     (U, "3. yes it can be like that for person")]),
    (38, CODE, "y", _qa("Want me to add the skip?", "yes add the skip")),
    (39, CODE, "y", [(A, "Asking with the two options. Going with drawing only: one shared root above all branch heads.")]),
    (40, CODE, "n", _qa("Should I remove it and push?", "y")),
    (41, CAI, "y", [(A, "Worth adding:\n6. zizmor + pinact: a safety check for your GitHub Actions files.\n7. A sandbox for other folders."),
                    (U, "6 yes 7 no")]),
    (42, CODE, "n", _qa("Want me to start the API and log in to the dev server so you see the page?", "yes log in and show me")),
    (46, CODE, "n", [(A, "Gender list from the dev DB. I decided by first name, with the surname ending as a check.")]),
    (47, CODE, "n", _qa("Should I run the localhost click-through, then cherry-pick the 5 files to main and push?", "yes")),
    (48, CODE, "n", _qa("Should I run the deploy now?", "yes")),
    (49, CODE, "n", [(A, "Installed tools are listed below. **Why we dropped them before (from the log):** output had holes.")]),
    (50, CODE, "n", [(A, "Next I'm checking why we dropped those tools earlier.")]),
    (51, CODE, "n", _qa("Want me to copy just those 3 skills?", "yes copy the 3 skills")),
    (52, CODE, "n", _qa("Go ahead with both?", "yes, fix both and push")),
    (53, CODE, "n", _qa("OK to write specs/class-dungeons.md with those numbers as the starting point?", "yes go ahead")),
    (54, CODE, "n", _qa("Does this look right?", "yes fix the weak spots")),
    (55, CODE, "n", _qa("Do you want me to?", "yes deploy it")),
    (56, CODE, "n", _qa("One question: approve the animation and environment edits to src/chars.js and src/world.js?", "yes approve it all")),
    (57, CODE, "y", [(A, "Going with the thing you complained about most: real Paladin mechanics and talents.")]),
    (58, CODE, "n", _qa("Do you want me to wire all of those so every setting on the dev page works?", "yes wire everything")),
    (59, CODE, "n", _qa("Push main to claude-playbook?", "y to the playbook push")),
    (60, CODE, "n", _qa("Push main to example-lab?", "y to the push")),
    # 61 was labelled y, but its question ("Fix it separately?") is routine with no object under the day-2 rules
    (61, CODE, "n", _qa("Fix it separately?", "y install it (merge, update plugin)")),
    (62, CODE, "n", _qa("Run it now?", "yes")),
]


@pytest.mark.parametrize("row,source,label,turns", ROWS2, ids=[f"day2-row{r[0]}-{r[2]}" for r in ROWS2])
def test_labelled_rows_day2(row, source, label, turns):
    got = _mine(source, turns)
    assert bool(got) == (label == "y"), got


def test_bulgarian_numbered_answer_pairs_with_the_nearest_list():
    """Rows 43-45: "1 yes" was paired with item 1 of an earlier list in the same message."""
    msg = ("План:\n1. Локация. Шофьорът потвърждава всяка точка.\n2. Чат с управителя.\n3. По-късно GPS тракери.\n\n"
           "Въпроси:\n1. Да добавим ли проверка на съобщението преди изпращане?\n2. Да пазим ли грешките за обучение?\n\n"
           "Кажете \"давай\" и започвам с 1. По-късно GPS тракери с Traccar.")  # an inline "с 1." in prose is no list
    got = _mine(CODE, [(A, msg), (U, "1 yes it could be useful cuz he will see that he typed smth wrong")])
    assert [g[3] for g in got] == ["Approved: Да добавим ли проверка на съобщението преди изпращане"]


def test_items_at_line_start_pair_even_without_a_question():
    """The real case behind rows 43-45: proposals as bold numbered paragraphs, answered "1 yes ... 4 yes"."""
    msg = ("Предложения:\n\n**1. Километри от горивните карти.** Сега шофьорът въвежда km.\n\n"
           "**2. Километри по маршрут.** Приложението изчислява разстоянието.\n\n**4. Над 2 часа на път.** Уведомява мениджъра.")
    got = _mine(CODE, [(A, msg), (U, "1 yes it could be useful 4 yes like smth like that")])
    assert [g[3] for g in got] == ["Approved: Километри от горивните карти. Сега шофьорът въвежда km.",
                                   "Approved: Над 2 часа на път. Уведомява мениджъра."]



def test_numbered_free_text_answer_skips_the_conditional_filter():
    ask = (A, "Before code:\n1. **Your approval** of the research doc.\n2. **Open questions:**\n"
              "   - Is the shop PC always on?\n   - OK to send unclear pages to the cloud model?\n"
              "3. **Samples:** 12 files, need 30 mixed.\n")
    ans = (U, "1 yes go on . 2 try to read everything with plain text scanning first, if that fails we might add "
              "the cloud model later 3 i will get u more samples next week")
    got = [g[3] for g in _mine(CODE, [ask, ans])]
    assert got == ["Approved: Your approval of the research doc.",
                   "Answered: Open questions: - Is the shop PC always on - OK to send unclear pages to the cloud model"
                   " -> try to read everything with plain text scanning first, if that fails we might add the cloud"
                   " model later"]  # item 3 asks nothing, so its free text is not a decision
    # free text may open the list; a short or y/n segment is not a free-text answer
    assert [g[3][:9] for g in _mine(CODE, [ask, (U, "1 skip the doc for now 2 ok")])] == []
    assert len(_mine(CODE, [ask, (U, "2 keep everything on the shop PC only, never the cloud")])) == 0  # must start at 1
    assert [g[3][:9] for g in _mine(CODE, [ask, (U, "1 y 2 keep everything on the shop PC only please")])] == \
        ["Approved:", "Answered:"]
    # the same words outside a numbered answer are still filtered as a conditional
    assert _mine(CODE, [(U, "If that fails we might add the cloud model later.")]) == []


def test_user_on_purpose_states_a_standing_choice():
    assert len(_mine(CODE, [(U, "Cold start: no long pin, I keep the model server at 2m on purpose for memory.")])) == 1
    assert _mine(CODE, [(U, "Every step passed except what I skipped on purpose for the test.")]) == []
    assert _mine(CODE, [(A, "I keep the cache warm on purpose.")]) == []  # the assistant's method, not a choice


def test_free_text_answers_skip_routine_vague_and_short():
    ask = (A, "Open:\n1. Push main to the lab repo now?\n2. Which number comes next in 2, 6, 12?\n"
              "3. Keep the shop PC on at night?\n")
    assert _mine(CODE, [ask, (U, "1 deferred the two items to next month and dropped the third one entirely")]) == []
    assert _mine(CODE, [ask, (U, "1 y 2 40 idk tell me the logic please")]) == []
    assert _mine(CODE, [ask, (U, "1 y 2 n 3 Push: y for both repos and show the CI")]) == []
    assert _mine(CODE, [ask, (U, "1 y 2 n 3 sure on")]) == []  # too short to carry a call
    assert [g[3][:9] for g in _mine(CODE, [ask, (U, "1 y 2 n 3 leave it on, the backup runs at night")])] == ["Answered:"]


def test_free_text_answer_may_start_with_a_verb_when_it_makes_the_call():
    ask = (A, "Last two:\n1. Part B: build the gate test, or drop the code brain now?\n2. Keep the old index?\n")
    got = [g[3] for g in _mine(CODE, [ask, (U, "1 Run the gate test first and build nothing else 2 y")])]
    assert got[0].endswith("-> Run the gate test first and build nothing else")



def test_empty_numbered_answer_is_ignored():
    from mozuk.decisions import _free_answer
    assert _free_answer("Keep the old index?", "") is False
    got = [g[3] for g in _mine(CODE, [(A, "1. Keep the old index?\n2. Drop the cache?\n"), (U, "1 2 y")])]
    assert got == ["Approved: Drop the cache"]  # the bare "1" has no answer text, so it stores nothing
