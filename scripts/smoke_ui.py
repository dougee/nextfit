"""Offline browser smoke test using a temporary database and local Chromium."""
import os, subprocess, sys, tempfile, time
from pathlib import Path
from urllib.request import urlopen
from playwright.sync_api import sync_playwright

with tempfile.TemporaryDirectory() as td:
    env={**os.environ,"NEXTFIT_DB":str(Path(td)/"test.db"),"NEXTFIT_PORT":"18765","NEXTFIT_HOST":"127.0.0.1","NEXTFIT_DISCOVERY_INTERVAL_MINUTES":"0","NEXTFIT_DASHBOARD_PASSWORD":"","NEXTFIT_TRIAL_APPROVED_RULE_ID":""}
    proc=subprocess.Popen([sys.executable,"-m","nextfit.app"],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        for _ in range(80):
            try:
                with urlopen("http://127.0.0.1:18765/api/dashboard",timeout=1): break
            except OSError:time.sleep(.2)
        else:raise RuntimeError("Server did not start")
        with sync_playwright() as p:
            opts={"executable_path":os.environ["CHROMIUM_PATH"]} if os.environ.get("CHROMIUM_PATH") else {}
            browser=p.chromium.launch(headless=True,**opts)
            page=browser.new_page(viewport={"width":1280,"height":900})
            errors=[]
            page.on("pageerror",lambda err:errors.append(str(err)))
            page.goto("http://127.0.0.1:18765")
            page.get_by_role("button",name="Settings").click()
            page.get_by_role("button",name="Load demo classes").click()
            location=page.locator("#location")
            location.locator("option",has_text="Demo Fitness Studio").wait_for(state="attached")
            location.select_option("demo fitness studio")
            assert page.locator("#calendar-list .row").count()>0
            assert page.locator("#calendar-list .row").filter(has_text="Demo Spin Studio").count()==0
            page.get_by_role("button",name="Follow weekly").first.click()
            page.get_by_text("Added recurring class.").wait_for()
            assert location.input_value()=="demo fitness studio", "Filter was reset by refresh"
            location.select_option("demo spin studio")
            assert page.locator("#calendar-list .row").count()>0
            assert page.locator("#calendar-list .row").filter(has_text="Demo Fitness Studio").count()==0
            page.get_by_role("button",name="Follow weekly").first.click()
            page.get_by_text("Following",exact=True).first.wait_for()
            location.select_option("")
            assert page.locator("#calendar-list .row").filter(has_text="Demo Fitness Studio").count()>0
            assert page.locator("#calendar-list .row").filter(has_text="Demo Spin Studio").count()>0
            page.get_by_role("button",name="Overview").click()
            upcoming_location=page.locator("#upcoming-location")
            upcoming_location.locator("option",has_text="Demo Spin Studio").wait_for(state="attached")
            upcoming_location.select_option("demo spin studio")
            assert page.locator("#upcoming .row").count()>0
            assert page.locator("#upcoming .row").filter(has_text="Demo Fitness Studio").count()==0
            upcoming_location.select_option("")
            assert page.locator("#upcoming .row").filter(has_text="Demo Fitness Studio").count()>0
            assert page.locator("#upcoming .row").filter(has_text="Demo Spin Studio").count()>0
            page.get_by_role("button",name="Resume scheduler").click()
            page.get_by_text("Scheduler running",exact=True).wait_for()
            page.get_by_role("button",name="Check due classes now").click()
            page.get_by_text("Simulated success",exact=True).first.wait_for()
            trial = page.locator("#booking-trial")
            trial.get_by_text("Checking on schedule", exact=True).wait_for()
            assert trial.get_by_role("button", name="Enable trial").is_disabled()
            assert trial.get_by_role("combobox", name="Recurring class").locator("option").count() == 1
            trial.get_by_role("checkbox", name="Session needs sign-in").check()
            trial.get_by_role("button", name="Save notifications").click()
            page.get_by_text("Notification settings saved.", exact=True).wait_for()
            assert trial.get_by_role("checkbox", name="Session needs sign-in").is_checked()
            if os.getenv("SCREENSHOT_PATH"):
                page.screenshot(path=os.environ["SCREENSHOT_PATH"],full_page=True)
            page.set_viewport_size({"width":390,"height":844})
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"),"Mobile page overflows"
            if os.getenv("MOBILE_SCREENSHOT_PATH"):
                page.screenshot(path=os.environ["MOBILE_SCREENSHOT_PATH"],full_page=True)
            assert not errors,errors
            print("PASS: location filters, simulated booking, disabled trial controls, notification settings, and mobile layout")
            browser.close()
    finally:
        proc.terminate()
        proc.wait(timeout=10)
