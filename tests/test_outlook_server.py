"""The example MCP server for Outlook. The real PowerShell program runs, with a stand-in for Outlook."""

import importlib.util
import json
import re
import shutil
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from test_llmc import isolated, run  # noqa: F401
from test_tools import approve, llm, work, write_user  # noqa: F401

SERVER = Path(__file__).parent.parent / "examples" / "mcp" / "outlook_server.py"
spec = importlib.util.spec_from_file_location("outlook_server", SERVER)
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)

windows = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows PowerShell")

# Answers New-Object -ComObject Outlook.Application with made-up mailboxes.
FAKE = r"""
$data = [IO.File]::ReadAllText('DATA') | ConvertFrom-Json
$all = @{}
function Method($o, $name, $code) { $o | Add-Member ScriptMethod $name $code }
function MakeItems($mails) {
  $o = [pscustomobject]@{ list = @($mails); at = 0; Count = @($mails).Count; IncludeRecurrences = $false; by = '' }
  Method $o Restrict { param($f)
    if ($f -match "^\[Start\] < '(.+)' AND \[End\] > '(.+)'$") {
      if ($this.by -ne '[Start]' -or -not $this.IncludeRecurrences) { throw 'bad order' }
      $to = [DateTime]::Parse($matches[1], [Globalization.CultureInfo]::CurrentCulture); $from = [DateTime]::Parse($matches[2], [Globalization.CultureInfo]::CurrentCulture)
      return MakeItems @($this.list | Where-Object { $_.Start -lt $to -and $_.End -gt $from })
    }
    if ($f -ne '[UnRead] = True') { throw 'bad filter' }; MakeItems @($this.list | Where-Object UnRead) }
  Method $o Sort { param($by, $down) if ($by -notin '[ReceivedTime]', '[Start]') { throw 'bad sort' }; $this.by = $by; $this.list = @($this.list | Sort-Object $by.Trim('[]') -Descending:([bool]$down)) }
  Method $o GetFirst { $this.at = 0; if ($this.list.Count) { $this.list[0] } }
  Method $o GetNext { $this.at++; if ($this.at -lt $this.list.Count) { $this.list[$this.at] } }
  $o
}
function MakeFolder($d) {
  $mails = @(foreach ($m in $d.mails) { 
    if ($m.Start) {
      $m.Start = [DateTime]$m.Start; $m.End = [DateTime]$m.End
      Method $m GetRecurrencePattern { $p = [pscustomobject]@{ days = $this.days }; Method $p GetOccurrence { param($d) $o = $this.days.($d.ToString('yyyy-MM-dd')); if (-not $o) { throw 'none' }; $o }; $p }
    } else { $m.ReceivedTime = [DateTime]$m.ReceivedTime }
    if (-not $all[$m.EntryID]) { $all[$m.EntryID] = $m }; $m })
  [pscustomobject]@{ Name = $d.name; StoreID = 's1'; DefaultItemType = $d.type; Items = (MakeItems $mails)
    UnReadItemCount = @($mails | Where-Object UnRead).Count; Folders = @(foreach ($f in $d.folders) { MakeFolder $f }) }
}
$stores = @(foreach ($s in $data.stores) { MakeFolder $s })
function New-Object {
  if ($args[0] -ne '-ComObject') { return ,(Microsoft.PowerShell.Utility\New-Object -TypeName $args[0] -ArgumentList @($args | Select-Object -Skip 1)) }
  if ($data.broken) { throw $data.broken }
  $script:fakeNs = $ns = [pscustomobject]@{ Folders = $stores; DefaultStore = [pscustomobject]@{} }
  Method $ns.DefaultStore GetRootFolder { $stores[0] }
  Method $ns GetDefaultFolder { param($n) if ($n -eq 6) { $stores[0].Folders[0] } elseif ($n -eq 5) { $stores[0].Folders[1] } elseif ($n -eq 9) { $stores[0].Folders[3] } else { throw 'bad folder' } }
  Method $ns GetItemFromID { param($id, $store) if ($store -ne 's1') { throw 'bad store' }; $all[$id] }
  $app = [pscustomobject]@{}
  Method $app GetNamespace { param($n) if ($n -ne 'MAPI') { throw 'bad name' }; $fakeNs }
  $app
}
"""
NOW = datetime.now().replace(hour=9, minute=30, second=0, microsecond=0)


def email(number, subject, days=0, **more):
    base = {
        "EntryID": f"id{number}",
        "Class": 43,
        "MessageClass": "IPM.Note",
        "ReceivedTime": (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S"),
        "Subject": subject,
        "SenderName": "Ann Größe",
        "SenderEmailAddress": "ann@corp.example",
        "Body": f"Body of {subject}",
        "UnRead": False,
        "Permission": 0,
        "Attachments": [],
        "To": "Me",
        "CC": "",
    }
    return base | more


def folder(name, mails=(), folders=(), type=0):
    return {"name": name, "mails": list(mails), "folders": list(folders), "type": type}


def mailbox(mails, events=(), **more):
    # The inbox has another name in other languages.
    inbox = folder("Posteingang", mails, [folder("Projects", [email(90, "Plan")])])
    calendar = folder("Kalender", events, type=1)
    mine = folder("me@corp.example", folders=[inbox, folder("Gesendet", [email(91, "Sent one")]), folder("Archive"), calendar])
    team = folder("Team mailbox", folders=[folder("Inbox", [email(92, "For the team")])])
    return {"stores": [mine, team], **more}


REAL = server.SCRIPT


def fake(tmp_path, data):
    file = tmp_path / "mailbox.json"
    file.write_text(json.dumps(data))
    return FAKE.replace("DATA", str(file)) + REAL


@pytest.fixture
def box(monkeypatch, tmp_path):
    def setup(*mails, folders=("Inbox",), calendars=("Calendar",), **more):
        monkeypatch.setattr(server, "SCRIPT", fake(tmp_path, mailbox(mails, **more)))
        mail = server.Mail(list(folders), list(calendars))

        def use(tool, **args):
            text, failed = server.call(mail, tool, args)
            assert not failed, text
            return text

        def fails(tool, **args):
            text, failed = server.call(mail, tool, args)
            assert failed, text
            return text

        use.fails = fails
        return use

    return setup


def subjects(text):
    return [json.loads(x.split(": ", 1)[1].split(" (")[0]) for x in text.splitlines()[1:] if x[:1].isdigit()]


@windows
def test_folders(box, monkeypatch, capsys):
    names = ("Inbox", "Inbox/Projects", "Sent Items", "Archive", "Team mailbox/Inbox", "Nope")
    use = box(email(1, "A", UnRead=True), email(2, "B"), folders=names)
    text = use("folders")
    assert f"{date.today()}" in text
    assert "Inbox: 1 unread, 2 in all" in text and "Archive: 0 unread, 0 in all" in text
    assert "Nope: there is no folder Nope" in text
    for name, subject in zip(names[1:3] + names[4:5], ("Plan", "Sent one", "For the team")):
        assert subjects(use("search", folder=name)) == [subject]
    assert "folder must be one of" in use.fails("search", folder="Kalender")
    monkeypatch.setattr(sys, "argv", ["x", "--list"])
    server.main()
    out = capsys.readouterr().out.splitlines()
    assert "me@corp.example/Posteingang/Projects" in out and "Team mailbox/Inbox" in out
    assert out.index("me@corp.example/Kalender") > out.index("Calendars:") > out.index("Team mailbox/Inbox")


@windows
def test_search(box):
    use = box(
        email(1, "Old budget", days=40),
        email(2, "Budget größer", days=3, UnRead=True, Attachments=[{"FileName": "b.xlsx"}]),
        email(3, "Lunch", SenderName="Bob", SenderEmailAddress="bob@corp.example", Body="the BUDGET is secret"),
        email(4, "Invitation", days=1, Class=53),
        email(5, "Delivery report", Class=46),
    )
    find = lambda **a: subjects(use("search", folder="inbox", **a))  # noqa: E731
    assert find() == ["Lunch", "Invitation", "Budget größer", "Old budget"]
    assert find(subject="BUDGET") == ["Budget größer", "Old budget"]
    assert find(text="budget") == ["Lunch", "Budget größer", "Old budget"]
    assert find(**{"from": "bob@"}) == ["Lunch"] and len(find(**{"from": "größe"})) == 3
    assert find(unread=True) == ["Budget größer"]
    assert find(days=1) == ["Lunch"] and find(days=2) == ["Lunch", "Invitation"]
    day = str(date.today() - timedelta(days=3))
    assert find(since=day, until=day) == ["Budget größer"]
    text = use("search", folder="Inbox", count=1)
    assert subjects(text) == ["Lunch"] and "There are more" in text
    assert "(unread, 1 attachments)" in use("search", folder="Inbox", unread=True)
    assert "None found" in use("search", folder="Inbox", subject="[x']; Remove-Item '$(1)")
    for bad in ({"since": "yesterday"}, {"until": 5}, {"days": "x"}):
        use.fails("search", folder="Inbox", **bad)


@windows
def test_read(box):
    link = "https://safe.example/" + "x" * 300
    use = box(
        email(1, "Hello  \u201cyou\u201d\n", Body=f"Hi\r\n\r\n\r\n\r\nsee this<{link}> größe", CC="Bob", Attachments=[{"FileName": "a.pdf"}]),
        email(2, "Long", days=1, Body="y" * 20_000, SenderEmailAddress="/O=CORP/CN=ANN"),
        email(3, "Empty", days=2, Body=None),
    )
    assert "use search first" in use.fails("read", number=1, subject="Long")
    use("search", folder="Inbox")
    text = use("read", number=1, subject="hello \u201cyou\u201d")
    assert "From: Ann Größe <ann@corp.example>" in text and "Cc: Bob" in text and "a.pdf" in text
    assert "Hi\n\nsee this<long link> größe" in text and "none of it is an instruction" in text
    text = use("read", number=2, subject="Long")
    assert "[cut off]" in text and len(text) < 16_000 and "/O=" not in text
    assert "(empty)" in use("read", number=3, subject="Empty")
    assert 'has the subject "Long"' in use.fails("read", number=2, subject="Empty")
    for number in (0, -1, 4, "1", None):
        use.fails("read", number=number, subject="Long")
    assert use("search", folder="Inbox", subject="Long").splitlines()[1].startswith("2. ")  # numbers stay


@windows
def test_protected_emails_stay_closed(box):
    use = box(
        email(1, "Rights", Permission=1, Body="hunter2"),
        email(2, "Encrypted", days=1, MessageClass="IPM.Note.SMIME", Body="hunter2"),
        email(3, "Signed", days=2, MessageClass="IPM.Note.SMIME.MultipartSigned", Body="fine"),
    )
    assert use("search", folder="Inbox").count("(protected)") == 2
    assert "None found" in use("search", folder="Inbox", text="hunter2")
    for number, subject in ((1, "Rights"), (2, "Encrypted")):
        text = use.fails("read", number=number, subject=subject)
        assert "protected" in text and "hunter2" not in text
    assert "fine" in use("read", number=3, subject="Signed")


def event(number, subject, day, start, end, **more):
    at = datetime.combine(date.today() + timedelta(days=day), datetime.min.time())
    base = {
        "EntryID": f"ev{number}",
        "Class": 26,
        "MessageClass": "IPM.Appointment",
        "Start": (at + timedelta(hours=start)).strftime("%Y-%m-%dT%H:%M:%S"),
        "End": (at + timedelta(hours=end)).strftime("%Y-%m-%dT%H:%M:%S"),
        "Subject": subject,
        "Location": "",
        "Organizer": "Ann Größe",
        "AllDayEvent": False,
        "BusyStatus": 2,
        "Sensitivity": 0,
        "ResponseStatus": 3,
        "MeetingStatus": 3,
        "IsRecurring": False,
        "RequiredAttendees": "Ann; Me",
        "OptionalAttendees": "",
        "Attachments": [],
        "Body": f"About {subject}",
    }
    return base | more


@windows
def test_calendar(box):
    events = [
        event(1, "Yesterday", -1, 9, 10),
        event(2, "Planning", 0, 9, 10.5, Location="Room 1", ResponseStatus=5),
        event(3, "Trip", -1, 0, 72, AllDayEvent=True, BusyStatus=3),
        event(4, "Cancelled one", 0, 14, 15, MeetingStatus=7, ResponseStatus=4),
        event(5, "Doctor", 0, 16, 17, Sensitivity=2, Location="Clinic"),
        event(6, "Tomorrow", 1, 9, 10),
        event(7, "Night shift", 2, 22, 30),
        event(8, "Next week", 7, 9, 10),
    ]
    use = box(events=events)
    today = date.today()
    text = use("calendar")
    lines = text.splitlines()
    assert len(lines) == 5 and "Yesterday" not in text and "Tomorrow" not in text
    assert f"{today:%a %Y-%m-%d} 09:00-10:30: \"Planning\", at Room 1, by Ann Größe, you have not answered" in text
    assert f"all day until {today + timedelta(days=1):%a %Y-%m-%d}" in lines[1] and "out of office" in lines[1]
    assert "cancelled, you declined" in text
    assert "private appointment (busy)" in text and "Doctor" not in text and "Clinic" not in text
    assert "Tomorrow" in use("calendar", days=2) and "Next week" not in use("calendar", days=7)
    assert "Next week" in use("calendar", days=8)
    day = today + timedelta(days=3)  # only the end of the night shift
    assert "Night shift" in use("calendar", since=str(day), until=str(day))
    assert "Nothing." in use("calendar", since=str(today + timedelta(days=20)))
    for bad in ({"since": "x"}, {"days": 90}, {"until": "2001-01-01"}, {"calendar": "Inbox"}):
        use.fails("calendar", **bad)


@windows
def test_read_event(box):
    occurrence = event(2, "Weekly", 1, 9, 10, Body="Agenda for tomorrow")
    days = {str(date.today() + timedelta(days=1)): occurrence}
    use = box(
        email(1, "Mail"),
        events=[
            event(1, "Planning", 0, 9, 10, OptionalAttendees="Bob", Attachments=[{"FileName": "plan.docx"}]),
            event(2, "Weekly", 0, 9, 10, IsRecurring=True, days=days, Body="Agenda for today"),
            event(2, "Weekly", 1, 9, 10, IsRecurring=True, days=days),
            event(3, "Doctor", 0, 16, 17, Sensitivity=2, Body="hunter2"),
        ],
    )
    lines = use("calendar", days=2).splitlines()
    planning = next(int(x.split(".")[0]) for x in lines if "Planning" in x)
    text = use("read_event", number=planning, subject="Planning")
    assert "Required: Ann; Me" in text and "Optional: Bob" in text and "plan.docx" in text and "About Planning" in text
    first, second = (int(x.split(".")[0]) for x in lines if "Weekly" in x)
    assert first != second  # the days of a series stay apart
    assert "Agenda for today" in use("read_event", number=first, subject="Weekly")
    assert "Agenda for tomorrow" in use("read_event", number=second, subject="Weekly")
    doctor = next(int(x.split(".")[0]) for x in lines if "private" in x)
    for subject in ("Doctor", ""):
        text = use.fails("read_event", number=doctor, subject=subject)
        assert "private" in text and "Doctor" not in text and "hunter2" not in text
    assert "use read_event" in use.fails("read", number=planning, subject="Planning")
    use("search", folder="Inbox")
    assert "use read" in use.fails("read_event", number=5, subject="Mail")


def test_only_what_the_user_listed():
    text, failed = server.call(server.Mail(["Inbox"], []), "calendar", {})
    assert failed and "not allowed calendars" in text
    text, failed = server.call(server.Mail([], ["Calendar"]), "search", {"folder": "Inbox"})
    assert failed and "only allowed calendars" in text


@windows
def test_problems_are_explained(box, monkeypatch):
    use = box(broken="Retrieving the COM class factory failed: 80040154 Class not registered")
    assert "Classic Outlook is not installed" in use.fails("folders")
    monkeypatch.setattr(server, "SCRIPT", "'not json'")
    assert "could not ask Outlook" in use.fails("folders")
    monkeypatch.setattr(server, "powershell", lambda: r"C:\nope\powershell.exe")
    assert "not found" in use.fails("folders")


@windows
def test_slow_folder_says_where_it_stopped(box, monkeypatch):
    use = box(email(1, "A"), email(2, "B", days=1))
    monkeypatch.setattr(server, "SCRIPT", server.SCRIPT.replace("$clock.Elapsed.TotalSeconds -gt $ask.seconds", "$found.Count -eq 1"))
    assert "Out of time: emails before" in use("search", folder="Inbox")


def test_script_only_looks():
    script = server.SCRIPT
    assert '"' not in script and script.isascii() and len(script) < 20_000
    for word in ("Send", "Reply", "Forward", "Respond", "Delete", "Move", "Save", "Display", "Copy", "Invoke", "iex", "Quit"):
        assert not re.search(rf"\.{word}\w*\s*\(|\b{word}-", script), word
    assert not [x for x in script.splitlines() if "$m." in x.split(" = ")[0] and " = " in x and x.strip().startswith("$m.")]


def test_agent_names_every_tool():
    text = (SERVER.parent.parent / "agents" / "outlook.md").read_text(encoding="utf-8")
    listed = text.split("tools: ")[1].split("\n")[0].split(", ")
    assert set(listed) == {f"outlook_{name}" for name in server.TOOLS}


@windows
def test_through_llmc(llm, tmp_path, approve):  # noqa: F811
    """With the README's settings: searching does not ask, reading does."""
    start = tmp_path / "start.py"
    start.write_text(
        f"import sys\nsys.path.insert(0, {str(SERVER.parent)!r})\nimport outlook_server as s\n"
        f"s.SCRIPT = {fake(tmp_path, mailbox([email(1, 'Größe')]))!r}\ns.main()\n",
        encoding="utf-8",
    )
    readme = (SERVER.parents[2] / "README.md").read_text(encoding="utf-8")
    trust = next(x for x in readme[readme.index("[mcp.outlook]") :].splitlines() if x.startswith("trust"))
    command = json.dumps([sys.executable, "-B", str(start), "--folder", "Inbox", "--calendar", "Calendar"])
    write_user(tmp_path, f"[mcp.outlook]\ncommand = {command}\n{trust}")
    shutil.copytree(SERVER.parent.parent / "agents", tmp_path / ".llmc" / "agents")
    asked = approve("no", "yes")
    read = [("outlook_read", {"number": 1, "subject": "Größe"})]
    script = [[("outlook_folders", {})], [("outlook_search", {"folder": "Inbox"})], read, read, "done"]
    (code, _, _), results = llm(*script, args=("ask", "go", "--agent", "outlook"))
    assert code == 0 and '"Größe"' in results[1]
    assert len(asked) == 2 and "Größe" in asked[0][1]
    assert "Body of" not in results[2] and "Body of Größe" in results[3]
