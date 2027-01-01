# Changelog

## 0.3.15 — a stored password or key stays out of the conversation: the new command `engram secret`

**If you stored a credential in Engram before this release, read this.** Its value is encrypted on disk, but when your
agent saved it for you, the same value also went into Engram's record of that conversation, in plain text. After the
update run `engram redact-keys`: it looks for the values you have stored, and for keys with a vendor's own shape, in
every saved page and lists the pages. `engram redact-keys --apply` takes them out. If you ever changed a secret with
`engram extend`, the new value stands in plain text beside the old encrypted one: `redact-keys` names that secret, and
`engram secret add <name> --replace` puts it right. It also names what it may not clean: the log of today and the
sessions that are open (run it again later), and entries sealed in a chain, which nothing can change. A backup made before, and your terminal's own transcript, still hold the value, so the
safest step is to replace the credential where it was issued. Do that after the cleaning: once replaced in Engram, the old
value is not known any more.

After this update, fully quit and reopen Claude Code: the tool descriptions and the skill are read when a session
starts.

**Secrets**

- **`engram secret add <name>` asks you for the value and hides what you type.** `engram secret list` shows the names,
  `engram secret run <name> -- <command>` gives the value to that one command as an environment variable,
  `engram secret copy <name>` puts it on your clipboard, `engram secret remove <name>` deletes it. No command prints a
  value. Secrets you stored before keep working under their names.
- **Your agent no longer takes a credential.** The `secret` kind has left the `engram_save` tool and `engram save`; both
  say what to ask you for. `engram extend` refuses a secret: it used to write the new value beside the encrypted one in
  plain text. When your agent runs `engram secret run`, a value the command prints is replaced by `[stored secret]`. At a real
  terminal nothing is replaced.
- **`engram secret-reveal` is gone.** It printed the value, and it matched a part of a name: asked for `db`, it could
  print the value of `a-db-test`. Names are matched whole now.
- **Engram knows the values you stored** and takes them out of everything it records, whatever they look like. Of a value of
  several lines it knows the whole, and each line that is one long key. One that does not open, because its key is missing, is named by `engram secret list` and `engram redact-keys`. A value
  shorter than 8 characters, or one plain word, is not recognised, and `engram secret add` says so.
- **A missing key file is said, never made again.** Without `~/.engram/secret.key` no stored value opens. Engram used to
  make a new key there, which opened nothing. Keep a copy of that file: no backup holds it.
- **The limit.** Whatever runs as you, your agent too, can read that key file, and a program can print what it was given
  in another form. This guards against accidents.

**What Engram leaves out of its records**

- **The keys of more vendors are recognised wherever they stand**: Telegram, DigitalOcean, Stripe, GitLab, npm, PyPI,
  Hugging Face, SendGrid and GitHub's fine-grained ones. They were caught only beside a telling name such as `TOKEN=`.
  A key with no shape of its own (Hetzner's, Cloudflare's) is still caught only there.
- **A password said in a sentence** ("the password is …", "password: …", `"password": "…"`) is left out when it mixes upper case, lower case
  and digits and holds no sign that code or a path is made of, such as `/`, `=`, `.` or `$`. Any other can be missed: to
  have a password recognised whatever it looks like, store it with `engram secret add`.

**Closing a session**

- **Closing a very long session no longer loads its whole record into memory.** On a made record of 100 MB it took
  1,128 MB of memory and takes 38 MB now; the page is the same.
- **A record that could not be read to its end is kept.** It was taken for an empty one and deleted without a page.

## 0.3.14 — learning from a very long transcript no longer ends the background worker

Nothing to do after this update.

**The background worker**

- **Learning from a very long transcript no longer takes the worker past its memory limit.** Engram reads your terminal's
  transcript of a session to learn which commands failed and what repaired them. It loaded all of the transcript it
  had not read yet, which took about six times that size in memory, and it saved its place only when it had read
  everything. On our machine a transcript of 999 MB ended the worker 11 times in 20 minutes at its limit of 2 GB: a
  worker that started again had no saved place to go on from. The transcript is now read one record at a time and
  the place is saved after every 16 MB: that file, 1,015 MB by then, was read in 6 seconds with 60 MB of memory for
  the whole process, and a worker stopped in the middle goes on from its last saved place. If this happened to you,
  `engram doctor` showed `service-ended-unclean` for a day, and your service manager's log says the process ran out
  of memory. Some steps still need memory in proportion to the session, closing it above all: engram then reads its
  own record of that session whole to write the page.

**The published tests**

- The tests of `engram retire` and `engram config-unset`, both new in 0.3.13, are in the published test suite, which
  runs on Linux, macOS and Windows. Those about a store that syncs need the `sync` extra and are skipped without it,
  as they are in that run.

## 0.3.13 — a question can be narrowed to one project, and from the tool too; a page that is no longer true can be retired; an answer names only the pages it cites

After this update, fully quit and reopen Claude Code: the tool descriptions and the skill are read when a session
starts.

**Asking**

- **A question can be narrowed to one project, and the tool can narrow too.** New on the command line:
  `engram ask "<question>" --project <name>` keeps only one project's pages: its name, `here` for the project of the
  folder you are in, `box` for the pages scoped to this machine. `all`, every project, is the default. `--kind <kind>`
  was there already. New in the tool: `engram_ask(kinds=[...], project="...")`; until now the tool could not narrow
  at all. A filter changes which pages compete, so the places it frees are filled with pages that pass it. A name
  that is no known project is refused with the names there are, and `here` is refused in a folder that is no project.
- **An answer says when narrowing would help.** When more pages matched than the answer has places, a line
  `↳ not it?` under the answer names the kinds and the projects of the pages ranked next, and how to reach them: the
  command's option and the tool's parameter. An answer a filter left empty says that the filter did it.
- **An answer names only the pages it cites.** The line `↳ also answered with:` under a cited page is gone. It named
  pages that had been cited in the same answer as that page for other questions, so it knew nothing of the question
  being asked. Even limited to pages that had shared two earlier questions, on 25 questions asked on our own store
  that line made up 33 of the 233 lines printed, and 88 of 286 when the questions were narrowed with
  `--project box`. (Until this release the command line printed it; the tool never did.)

**Retiring a page**

- **`engram retire <page> --reason "<why>"` takes a page that is no longer true out of the answers.** The page moves
  to the store's `retired/` folder with its bytes unchanged and the reason is sealed in the log. With
  `--by <newer page>` the links to it lead to the page that replaces it, and the log records which page that is.
  `--undo` brings the page back; links that `--by` moved stay on the newer page. On the machine that holds the
  retired copy, opening the page by its name (`engram ask <page>`) says when and why it was retired and what
  replaced it; the `retired/` folder itself is not synced.
- **A retired or merged page stays away on a store that syncs** (sync is not released yet; this is for when it
  is). A pull wrote every page the device did not have, so
  a page that one device had merged into another page came back with the next pull, and a retired one would have.
  The pull now reads the log first: it does not write such a page again, and it moves out the copy of a page that
  another device retired. A page saved and sealed under that name again after the retirement is kept.
- `engram lint` reports a link to a retired page that nothing replaced as a retired link, which is no defect. It
  reads the retirement from the log, so a device that never held the page says the same.

**Settings**

- **`engram config-unset <key>` removes one line of a config file.** A setting that a release retired is ignored
  with a warning until its line is gone; until now the line had to be removed by hand. The command
  removes the line from the store's `config.toml` and from the machine's own config file, wherever it is set, and
  changes no other byte. It works on a top-level key.
- **The settings `site_origin` and `site_host` are retired.** They belonged to a check of our own web site that was
  part of the published package and could work only in our repository. The check, its row in `engram doctor` and the
  two settings are gone from the package; if a config file of yours sets one, the store's or the machine's own,
  engram says so and names the command above. With the check gone, `engram release` no longer keeps the install
  scripts in each release folder, as 0.3.12 had begun to.

**The log**

- **A failure that came with no error is logged as what was reported.** Some failures have no exception to show, for
  example a model that returned nothing. Their log line ended `NoneType: None`; it now reads `reported:` and what
  happened.

**Updating and the documentation**

- **Going back to an older release: the order is said right.** When the release you name with `engram update --to`
  is older than your store's format, engram told you to restore the backup from before the upgrade after installing
  that release. The installer refuses to install while the store is in a newer format, so the backup is restored
  first; the message says so now.
- **The documentation was read whole against the code.** Corrected: what the session-start hook shows, the `judge`
  example, and what `engram doctor` reports. New in the guides: `engram missed`, `engram title`, opening a page by
  its name, `engram doctor <name>`, the `given-up` row, what `config-unset` is for, and the `declared` project
  setting.

## 0.3.12 — a spent model limit no longer makes engram give up on a session; what it gave up on says why and can be tried again

Nothing to do after this update.

**Model work** (it concerns you only with the model on, `profile = full`)

With the model on, engram splits a session into frames, and turns a frame worth keeping into a typed page. Each
session gets three attempts at the first, each frame three at the second. After a third attempt that produced
nothing, engram no longer tries that session or that frame.

- **A model call that was not sent is not an attempt.** When the day's token limit is spent, or a function you set
  in `llm_before_call` refuses a call, no attempt is counted and no error is logged. Before, three such passes made
  engram give up on a session for good. And a frame that waited for the model wrote an ERROR line each time it was
  asked again: on our machine 8 waiting frames wrote 248 such lines in one day. The log now says, as a warning, that
  the model could not be asked, and the work waits.
- **A frame that could not be worked on is charged no attempt either**: no model was there to ask, or the frame
  already had its page. Sessions already had this rule; frames did not.
- **An attempt that produced nothing keeps when it ran and why.** Until now only a number was kept. `engram doctor`
  has a row `given-up`: how many sessions and frames are no longer tried, by the cause of each attempt. The causes:
  there was no conversation text to read; no stretch of the session qualified for a frame; the model answered that
  nothing was settled; the model's reply was empty; the model's reply could not be read; every frame the model
  drafted was refused as incomplete or too general; the model named no kind that can be saved; the engram the model
  drafted could not be saved. An attempt from before this release reads *charged before causes were kept*. The row
  is shown only while something is given up.
- **`engram reframe --given-up --reason "<why>"` gives all of them another round.** Use it after an outage or a spent
  quota that counted attempts nobody made. It is run by hand; nothing runs it on a schedule.
  `engram reframe --session <id> --reason "<why>"` re-opens one session, as before.

**The health report**

- **One capped model reply is information.** A single reply that hit its output cap raised the fault
  `op-output-capped` and warned every session for 24 hours. It is a row in `engram doctor` now; sessions are warned
  when one operation is capped twice within 24 hours, which is what a cap that is too small looks like.
- **The guard's refusal names only what you have.** The text that stops `git checkout <file>` and
  `git restore <file>` over uncommitted work named a page that exists only in our own store.

**The source**

- **Comments in the published source were read and corrected.** The published code is a copy of ours with the
  references to our internal records taken out of its comments. A program did that and then tidied the sentence, and
  it left some sentences broken or saying something else; a comment in `pyproject.toml` printed `pip install -e.`,
  without the space. The program now removes such a reference only where it stood as a label and refuses the rest,
  more than 300 comment lines were reworded by hand, and independent readers read the whole difference before this
  release. A long comment, or one that tells our own history, is still left out whole, and a docstring is published
  as its first paragraph, or empty when that paragraph is our own history. Apart from the wording of a few texts
  engram prints, no code changed with it.
- **The installers show all their steps.** The published `install.sh` showed the headings of steps 1, 3 and
  4 only, and `install.ps1` lacked the heading of its last step: a heading was left out with the comment under it.
  Each numbered heading is published now.
- **`engram release` keeps the install scripts of its commit.** On a machine that runs engram from a git checkout,
  each release folder now holds the four install scripts beside the package. Only the check of a site published
  from that checkout (the setting `site_origin`) reads them.

## 0.3.11 — a first install says what it has and what it lacks; the model is set up by commands and survives an update; a hook can no longer stop your agent

**If you turned the model on (`profile = full`), do two things once after this update:**

1. `engram config-set profile full`. Until this release every update and every reinstall wrote the profile back to
   `minimal`, without a word: no model call, no local text encoder, no timestamp. This update keeps the profile it
   finds, but an earlier one may already have reset yours. `engram doctor` now says whether the model is on.
2. `engram backup`. Under `profile = full`, an install without the optional timestamp client (the installer does not
   bring it) made no daily backup: the step before the backup failed every hour. Your store was not touched; what is
   missing is the snapshots. The daily backup resumes with this release, and `engram backup` makes one now.

**Installing, and the first hour**

- **The Unix installer puts `engram` on your PATH itself**, asks for git before it makes anything, and says
  *Installed.* only when the terminal is connected to engram. When the command it installed will not be found, it
  says so, with the line to add.
- **Where nothing starts the background worker, the start of a session does.** On a machine with no systemd user
  session, no cron and no Scheduled Task, `engram init` and `engram doctor` say so, and the session-start hook starts
  the worker. With cron, `init` starts it at once and no longer leaves up to five minutes without one.
- **`engram doctor` reads to someone who has never seen it.** A worker that is not running is said in those words,
  with what starts it on this machine. A machine that has served no tool call yet, a session the hourly cycle is
  about to write, and `systemctl` on a machine systemd does not run are no longer shown as faults. *Report this row*
  says where.
- **The worker writes no page of its own into a new store**, and a session whose terminal is gone is no longer
  counted as live.
- **`engram uninstall --delete-all` deletes this store's snapshots too**, names by path what it deletes before it
  asks, and speaks of a server copy only when there is one. The uninstall scripts end by saying how the data they
  kept is deleted.

**The model**

- **`engram doctor` has a `model` row**: is the model on, was a key found, has a call been answered, and which model
  the calls run on. It says when the key is in your shell only, where the background worker cannot read it.
- **The key.** `OLLAMA_API_KEY` is read too, and only when the address is Ollama's own: it is never sent to another
  provider. Under `profile = minimal` no model call is made, key or no key.
- **`engram config-set llm.base_url <address>`** points engram at another service that speaks the same protocol. A
  word that is no address is refused. The address is kept in this machine's own settings file, so a synced store
  never carries one machine's address to another; an address already in the store's file is moved at the next
  `engram init`.
- **`engram extras`** lists the optional parts of an install (`embeddings`, `anchor`, `sync`, `secrets`),
  `engram extras add <name>` adds one, and an update keeps what you added. A command that needs a part you do not
  have says so, with the command that adds it.
- **A function of your own can be asked before every paid model call** (`llm_before_call` in the config): it gets
  the purpose and the model and may refuse. A refusal stands for 15 minutes for that purpose, and a lane held by a
  limit you set is shown as waiting, not as stuck.
- **The local text encoder takes two threads**, not every core of the machine.

**Hooks, saves and the session**

- **A hook can no longer stop your agent because the plugin is newer than the engine.** A hook that calls the engine
  with a command or an option it does not have yet is answered with success and one line in `hooks.log` that names
  `engram update`. Before, the terminal showed an error on every prompt until the engine was updated.
- **A hook's payload is read the same way on every system.** The wait for it used a call that, by Python's own
  documentation, takes only sockets on Windows, so there most hooks were told they had been sent nothing. It is a
  thread now, and this release's checks run it through a real pipe on Linux, macOS and Windows.
- **The arc ask no longer arrives as an error.** It is shown as feedback at the end of a turn, it waits for the
  session's first turn, and it stands down when the arc is already written and current.
- **A deliberate save that carries a credential is refused, at every door.** A command that declined says
  *refused*, not *failed*, and the tool server no longer counts its own refusal as a failed call.
- **A backup carries no key and says so.** The key that opens a saved secret is this machine's and is in no
  snapshot; `engram backup` names it as a file to keep.
- **A project that was renamed or merged stays known.** What was stored under the old name is still read, and a
  folder that gets a remote of its own name is still the same project.

**The upkeep cycle**

- **Encoded data in a page is not words.** An unbroken run of 200 or more letters, digits and `+ / = _ -` (a picture
  a session read, a file in base64) holds no term of the index. On our store one conversation page of 181 MB had
  4,373,167 distinct "terms" and took the cycle past its 2 GB memory cap twice; it has 28,113 now. The first cycle
  after this update counts every page again, once.
- **The cycles no longer compute what nobody read.** The once-a-day work runs no embedding pass and the hourly
  cycle no link pass; suggested links are computed when you ask (`engram suggest-links`).
- **The worker asked to stop, stops**, and so does the advisor: about 1 stop in 70 was lost before.
- The plugin is 0.1.38. A session that is already open keeps its old hooks and tool server; start a new session.

## 0.3.10 — a tool call the recorder missed is rebuilt; the tool-call warning no longer stands on records nobody could judge

- **A tool call its hook never recorded is rebuilt at the end of the turn.** A failed call was already rebuilt from
  the transcript. A successful one is now rebuilt too, once, and only after the model has answered past it, so the
  hook of a call that is still running is never raced. A turn that was handed over to the daemon is left to the
  daemon. On our machine, of 15,680 calls the hook recorded, none was written after the model's next message.
- **The tool-call warning no longer stands on records nobody could judge.** A tool server keeps the code it started
  with until its session ends. One started under an older engine records a request it turned away as an error and
  nothing more, and each such record kept the warning standing for seven days in every session's opening card.
  `engram doctor` now counts these apart, as *could not be judged*, and raises no warning for them. A failure that a
  current tool server reports still warns.
- **`engram --help` says what `note` and `used` do for you.** `note` writes a sealed note that `ask` can find;
  `used` says that a card you were shown answered the question.
- **The hook before a compaction records how long it took**, one figure for each of its two halves, so its
  30-second limit can be judged from a record.
- No store migration in this release, and the plugin is unchanged (0.1.36). A session that is already open keeps its
  old tool server; start a new session to get the current one.

## 0.3.9 — a hook has a time limit and a recorder never loses its turn to it; the upkeep cycle needs half the memory

- **Every hook has a time limit.** Each command the plugin wires now carries one: 60 seconds for the session-start
  card and for the hooks that record your session, 30 seconds for the hooks that speak to the model, 5 seconds for
  the session-end signal. Before, a hook ran under the terminal's own default, ten minutes in Claude Code, so one
  stalled hook could hold a turn that long. On our machine the slowest hook in four days took 20 seconds.
  `scripts/install_session_hook.py`, for a terminal without the plugin, writes the same limits.
- **A recorder that runs out of time hands its turn over.** The hook that records a prompt or a tool call gives up
  by itself after 25 seconds, well before its limit. What it held is written to a file, and the daemon writes it into
  the session's record within about a minute, once. A turn still waiting after ten minutes is a fault,
  `capture-handover`, and `engram doctor` names the command that writes it. `engram doctor` also says when the plugin
  your terminal loads carries no limits yet.
- **The arc ask is short after the first time.** The request to write the session's arc is given whole once a
  session and in one line after that; after a compaction it is whole again. A hook that has nothing to report no
  longer prints a status line.
- **The upkeep cycle needs about half the memory.** The index build ranks pages against a table kept on disk: on our
  store its peak went from 1,510 MB to 773 MB, with the same rows. Verifying the chains reads each file once and keeps
  none of them in memory.
- **A cycle says where its memory went, and where it stopped.** The slow cycle records its memory by stage.
  `engram doctor` shows how close the cycle ran to its service's memory cap and warns from 70%. A cycle that ended
  without completing names the stage it was in. A cycle cut off because its service was stopped is recorded as
  interrupted, not as failed. A page removed while the cycle was running no longer ends the cycle.
- **`engram --help` shows the commands you type by hand.** The whole list is `engram help --all`, grouped.
- **A setting inside a section is a setting.** `engram config-set`, `engram config-get` and `engram config` reach the
  keys of `[llm]`, `[threads]` and `[frames]` as `<section>.<key>`.
- **`engram anchor-status` says what a proof holds.** A proof that names a Bitcoin block is reported as confirmed in
  that block; before, every proof read as pending. What is not a root on record is refused.
- **A failed or refused tool call is on record** with where it was answered and why, in one line that holds no
  argument value. `engram doctor` shows it.
- **The gate on shell commands is a declared hook.** `engram doctor` says when it is missing. If the gate itself
  fails, the failure is recorded and the command is not refused.
- **Files changed before a session opened are not counted as its work.** They get their own label and do not make
  the session owe an arc. A compaction is not treated as a new opening.
- The check that runs at the end of every reply reads one session's lines, not the whole work record (on our store
  193 ms became 63 ms).
- No store migration in this release. After updating the engine, update the plugin (it is 0.1.36) and start a new
  session: hooks are read when a session starts.

## 0.3.8 — a fault says what to do about it, and the tool door has every way out it names

- **Every fault says what to do.** Under each fault `engram doctor` now shows one sentence of one honest kind: a
  command that repairs it, where the cause can be read, or that nothing needs running and when the fault clears. A
  sentence names no command the engine does not have, and every repair a sentence names is run once by a test. The
  session card and the prompt notice stay short: they point to `engram doctor`.
- **`engram doctor <fault-name>` writes the steps where the repair is yours to make.** Four faults have such a note:
  `disk`, `unreadable-pages`, `sessions-without-page` and `hook-failures`. A note says what the fault means, what Engram
  cannot do about it, the steps to take by hand, and how you know they worked. It is built when you ask, from the same
  values the check holds, and every step it gives is taken once by a test. For any other fault the command prints
  that fault's row and its sentence.
- **A loss nothing can repair is a warning for 30 days.** A session nothing was kept of counts toward
  `sessions-without-page` for 30 days from the day it was over. After that no session is told about it;
  `engram doctor` still lists it, in a section of its own.
- **Three false alarms are gone.** A session in which nothing was said to the model (only `/resume`, `/exit` and the
  like) is no longer counted as lost. A session without frames is a fault only where framing is turned on
  (`frames_enabled`). A session whose page was rebuilt from your own prompts by `engram backfill-prompts --apply` is
  no longer counted as lost.
- **MCP: a new tool, `engram_extend`, and two inputs the save tool now declares.** `engram_extend` adds text to the
  slots of a page that already exists: it is what a refused near-duplicate sends you to. `engram_save` declares
  `force` (save anyway, when it really is a different thing) and `context` (what was in flight when you learned it);
  the server already accepted both and no caller was told. A duplicate refused through a tool now names these tool
  forms, where it used to name shell commands to a caller that may have no shell.
- **A refused duplicate says it once:** that nothing was saved, the one command that adds to the existing page (in
  single quotes, so it can be pasted), and `--force` for a thing that really is different.
- **A tool call is reported as what it was.** A failed `engram_ask`, and a call a running server hands to newer code,
  now reach the model as errors; they used to read as answers. The doctor's count of tool calls covers seven days as
  it says, and counts a refusal apart from a failure.
- **The daemon's once-a-day run no longer gets a second cycle started beside it.** The slow cycle keeps its running
  mark for as long as its process works; on our machine a second cycle beside the long run had the service killed
  for memory. A cycle that fails is recorded by its own last words and where it failed.
- **`engram --version` reports the version of the code it runs.**
- The disk row names the filesystem the store is on.
- No store migration in this release. After updating, reload the plugin (it is 0.1.35) and reconnect the MCP server
  once, so open sessions get the new tool and the updated skill.

## 0.3.7 — a name opens the page, an answer says what it found, and hooks say less

- **Security fix — a secret saved a moment ago could be found by `engram ask`.** In 0.3.6, from a save until the
  background indexing ran (about a minute), a question could cite a page from a part of the store `ask` does not search:
  a `secret`, a session transcript. A secret's value stayed encrypted throughout — what a question could show was the
  page's name, and with `--text` the page as stored: its header, its question and the encrypted value. A page saved a
  moment ago is now found only where it is found once indexed.
- **A page's name given to `engram ask` opens the page.** Words are searched; a name, with or without `[[ ]]`, is opened —
  no flag needed. A page that fits one answer (about 12,000 characters) is printed whole. A longer one opens as its
  start and one line for each part not printed; every such line ends with the exact `engram ask "…"` that opens that
  part, so a page of any size can be read to its end, in whole items and never cut mid-sentence. `name#section` opens
  one section. Session transcripts open the same way, by whole turns. A secret is never opened.
- **Each line of an answer says what kind of page it is and whose:** `[[name]] · gotcha · myproject — what the page
  says`. A page from another project is visible as one before you open it. On the command line a page already in the
  answer is no longer listed again as "also answered with".
- **Advisor cards are off unless you turn them on.** A card is a page offered by a hook while you work. The setting
  `advisor_cards` was on by default; it is now off, and `engram config-set advisor_cards true` turns it on. If you
  relied on cards, set it after updating. The session-start card and the reminder to update the session arc do not
  depend on it. (On our own store, 152 of 17,538 offered cards were read in the session that got them.)
- **Hooks say less, and say each thing once.** A fault is told once per session in one short line, and `engram doctor`
  keeps the detail. The warning that another session is working in the same checkout leads with the message and names
  each path once. The reminder to update the session arc comes when something new landed, once more after a whole turn,
  then not again.
- **A commit is recognised from the repository itself**, in the call that made it — on any branch or worktree, however it
  was made. Where there is no repository, a saved page is what raises the reminder.
- **The skill is rewritten.** It was checked against what each command does today and is 38% shorter (26,999 →
  16,620 characters), with every instruction keeping its reason. Tests now hold it to the product: the address forms and
  page kinds it teaches are the ones the commands accept.
- **Saving checks for a near-duplicate faster:** the check reads an exact index of what the comparison reads — on our
  store 55 ms where the full comparison took 2,830 ms, with the same verdict.
- **The line that reports a fault points to `engram doctor` for each fault's evidence**, which is what the doctor shows.
- No store migration in this release.

## 0.3.6 — saving never waits, and every session starts with where the last one left off

- **Saving never makes you wait.** A save returns as soon as the page is written and sealed, and says so — `saved … ·
  sealed seq N · queued: index, context`. The index, links, the project's cross-session summary and the session arc's
  facts are brought up to date in the background within about a minute. A page you saved a second ago is still found by
  search, by session start and by the advisor. Updating the session arc went from about a minute to under a second.
- **Session start is shorter and says where you left off:** the project, the last session and when it ended, how many
  commits landed since, then what to do next, what is owed and what is in progress — everything else is one line with a
  way to open it. After a context compaction it no longer pastes the whole project history.
- **Several sessions in one checkout no longer flood the start** with the same changed files listed once per session,
  and are not reported as working against each other.
- **`engram config-set` now changes only the setting you name.** It used to rewrite the whole `config.toml`: every
  comment was dropped, and every `[projects]` list was saved as text, so those project declarations silently stopped
  applying. It now edits that one line, refuses any change that would touch another setting, and can never leave a
  half-written file. `engram doctor` names a `[projects]` entry an earlier `config-set` damaged, and `engram repair`
  restores it (the dropped comments cannot be recovered).
- **Every page is sealed the moment it is saved, whatever saved it.** Notes, remembered commands, ideas, session pages
  and imported memory used to be sealed only by the background worker's next slow cycle. Until then the page was
  unsealed, and a store whose first page came that way was refused by the next command or reported as tampered by
  the integrity check. Now every writer goes through the one save that writes and seals.
- **Saving no longer makes the next index update recount how often every page was used.** The count is redone only
  when a page was actually cited or renamed.
- **This release migrates your store** (format 1 → 2), after the verified backup the installer always takes first: it
  seals pages saved before a save sealed its page, so the integrity check passes on a store upgraded before the
  background worker ever ran.
- **`engram repair` fixes a record that was written twice** after an interrupted write, so the integrity check comes
  back clean; and `engram verify-chain` now notices a chain the store requires going missing.

## 0.3.5 — an update keeps your answers, nothing is left behind, and the slow cycle says where its time goes

- **An install or `engram update` no longer asks the project question again.** It asked on every run, and pressing Enter
  replaced an earlier choice with the default. A store that has an answer keeps it; only `--projects` changes it.
- **A write that is interrupted no longer leaves a file behind forever.** Every file engram writes goes through one
  writer with one naming rule, and the background worker now cleans up after an interrupted write in engram's own
  folder and its backups as well as the store — on the machine this was found on, 3,349 such files had piled up.
- **The background worker's slow cycle records how long each of its steps takes**, and a cycle stopped at its time
  limit says which step it was in.
- **Fewer, truer warnings.** The log no longer warns on every command that Claude Code did not report an exit status
  (results come from the session transcript); a check now speaks only if those results stop arriving. New Claude Code
  bookkeeping records are recognised instead of being logged as unknown.
- **The background worker's sleep-aware timing keeps its own file**, so two processes never write the same one.

## 0.3.4 — laptops that sleep, updates that stop cleanly, and a clear start

- **A laptop that slept is not a broken worker.** A background cycle that was running when the machine went to sleep
  was killed on waking and reported as an error ("exceeded 900 s"): its running time counted the whole night. Running
  time now counts only time the machine was awake, and a cycle no one is watching still reads as stalled.
- **`engram update` stops the background worker by asking it**, waits for it to finish what it is doing, and only then
  installs. A cycle stopped for an upgrade is never counted as an error.
- **Every install ends with what to do next** and a link to the getting-started guide, which now has a "right after
  installing" section. The installer no longer lists the Claude Code steps it has just done.
- **`engram doctor` is calm on a new store**: "nothing to measure yet" is information, not a warning; on Windows it says
  who can open the store instead of "cannot tell".
- **`engram update` handles a slow network**: it retries, says plainly when GitHub cannot be reached, and can continue
  when only the release notes are unreadable.
- **On macOS, a process that has exited is no longer read as running** while nothing has collected its exit, so
  `engram update` no longer waits out its whole grace for a worker that has already stopped.

## 0.3.3 — Windows: the background worker and backups

- **Daily backups work on Windows.** The backup holds the store's locks while it reads, and Windows locks are
  mandatory, so reading the lock files themselves failed ("Permission denied"). Lock files hold no data and are no
  longer archived.
- **The background worker no longer trips over a file another program is reading.** Windows refuses to replace a file
  that is open elsewhere, even for a moment; engram now retries briefly instead of failing.
- **The installer's text is readable on non-English Windows**, and `init`'s question no longer prints after your
  answer.

## 0.3.2 — Windows: re-installing and updating

- **`engram init` no longer crashes on a second run on Windows** ("bad escape \U"). A path written into engram's
  config was read as a pattern; text is now always inserted literally.
- **The machine config is valid TOML on Windows.** A store path like `C:\Users\...` was written unescaped, so the file
  could not be read and engram fell back to the default store location without saying so.
- **The Windows installer shows everything you need to see:** `init`'s question and `engram doctor`'s report were
  collected silently instead of displayed.

## 0.3.1 — fixes from the first real Windows install

- **The installer no longer looks hung.** `engram init` asks one question when you are at the terminal (how to tell
  your projects apart); the installer hid its output, so the question was invisible. It now runs live, on Windows,
  macOS and Linux.
- **`engram doctor` works on non-English Windows.** Output from other programs (such as `claude mcp list`) was read in
  the system code page (cp1250 on a Czech Windows) and crashed on UTF-8; every such read now decodes UTF-8.
- Update with `engram update`.

## 0.3.0 — Windows, and upgrades that keep your store safe

- **Windows works end to end:** the background worker and the advisor (pages offered while you work) now run on
  Windows, over a private local channel — a free port chosen by Windows, both sides authenticated, every message
  encrypted. A per-user Scheduled Task keeps the worker running; no admin rights.
- **One install path per OS**, safe to re-run: each install builds a fresh environment beside the old one, upgrades even
  while Claude Code is open, offers to install Python if it is missing, and removes an older copy that would shadow it.
- **`engram update`** shows what changes between your version and the latest release, says if it migrates your store,
  and asks first. `engram update --check` only compares. Install and update fetch tagged releases, never a branch;
  `ENGRAM_VERSION=vX.Y.Z` pins one.
- **Upgrades cannot lose your data:** the store records its format; a verified backup is taken before every upgrade
  (the last three kept); migrations run one sealed step at a time; an older engram refuses a newer store instead of
  misreading it.
- **Uninstall:** `uninstall.sh` / `uninstall.ps1` remove engram and keep your store.
- **Backups need no `openssl` program** (it was missing on Windows); every existing backup still restores.
- **`engram doctor`** speaks plain language, and reports the store's format and last migration.

## 0.2.0 — first public release

- **Capture:** every session becomes a page at its end, and a crashed session is recovered at the next
  start. Typed pages — gotcha, fix, decision, memory, command, infra, deferred, secret — through one
  authoring door (`engram save` / `engram_save`) that requires each kind's fields.
- **Continuity:** each session closes with its arc (what it was about, what to do next); a per-project
  page derives what is still owed; session start leads with both.
- **Recall:** index-first `engram ask`, returning page names with labels and text on request; a context
  graph that records the question side; per-project and recent first.
- **The advisor:** pages offered on a prompt or before a tool call, when the work matches; runs in its own
  supervised process and says when it is absent.
- **Trust and integrity:** evidence-derived trust (verified · source authority · used); an append-only
  hash chain with typed sidechains; optional Bitcoin anchoring via OpenTimestamps.
- **Optional model layer:** session frames, cross-session threads, distilled pages — on any
  OpenAI-compatible endpoint, local or hosted, with per-tier model choice and an output cap on every call.
- **Safety:** one credential scrubber on every capture path; captured text defanged; owner-only store;
  encrypted, tamper-evident backups.
- **Interop:** `engram export --okf` writes an Open Knowledge Format v0.1 bundle; `engram bootstrap` seeds
  a store from existing `CLAUDE.md` / `MEMORY.md` notes.
- **Install:** one-command installers for Linux, macOS and Windows; `engram doctor` reports every part.
