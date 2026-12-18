# SPDX-License-Identifier: AGPL-3.0-or-later
"""The `mozuk-monthly` scheduled task (F36): XML and the one registration command. Registers nothing."""
import sys
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

TASK_NAME = "mozuk-monthly"
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")


def task_xml(repo, python=sys.executable, today=None, push=False):
    """Day 1 of every month at 09:00, run at the next logon when missed. The action is report-and-push only."""
    t = today or date.today()
    y, m = (t.year + 1, 1) if t.month == 12 else (t.year, t.month + 1)
    months = "".join(f"<{x} />" for x in _MONTHS)
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Mozuk: write the numbers-only monthly report (pushed only if a lab_remote is configured).</Description>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>{y:04d}-{m:02d}-01T09:00:00</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByMonth>
        <DaysOfMonth><Day>1</Day></DaysOfMonth>
        <Months>{months}</Months>
      </ScheduleByMonth>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT2H</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(str(python))}</Command>
      <Arguments>-m mozuk forge report{" --push" if push else ""}</Arguments>
      <WorkingDirectory>{escape(str(repo))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def run_task(cfg, out=print):
    from mozuk.forge.feedback import lab_repo
    xml = task_xml(lab_repo(cfg), push=bool(cfg.get("lab_remote")))
    p = Path(cfg["data_dir"]) / "forge" / f"{TASK_NAME}.xml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(xml, encoding="utf-16")  # schtasks wants UTF-16 with a BOM
    out(xml)
    out("Nothing was registered. To register, run this command yourself:")
    out(f'schtasks /Create /TN {TASK_NAME} /XML "{p}"')
    out(f"Then check: schtasks /Query /TN {TASK_NAME} /XML")
    return 0
