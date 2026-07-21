#!/usr/bin/env python3
import os
import sys
import json
import re
import time
import shutil
import hashlib
import argparse
import subprocess
import getpass
import csv
import base64
import secrets
from datetime import datetime, timedelta
from dotenv import load_dotenv

# Selenium imports
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import NoSuchElementException, TimeoutException

# Load .env file
load_dotenv()

class NHSRecordsDownloader:
    def __init__(self, options=None):
        self.options = options or {}
        self.download_dir = os.path.join(os.getcwd(), 'nhs_downloads')
        self.use_1password = self.check_1password_available()
        self.download_history = {}
        self.download_history_file = ""
        self.driver = None
        self.wait = None

        self.setup_download_directory()
        self.check_rate_limit_lock()
        self.load_download_history()
        self.setup_driver()

    def check_1password_available(self):
        try:
            res = subprocess.run(['op', '--version'], capture_output=True, text=True)
            if res.returncode == 0:
                print("✓ 1Password CLI detected")
                return True
            else:
                print("⚠️  1Password CLI not found. Using environment variables.")
                return False
        except Exception:
            return False

    def get_1password_credentials(self):
        print("Fetching credentials from 1Password...")
        account = os.getenv('ONEPASSWORD_ACCOUNT')
        account_flag = ["--account", account] if account else []

        # Check if signed in
        res = subprocess.run(["op", "whoami"] + account_flag, capture_output=True, text=True)
        if res.returncode != 0:
            print("❌ 1Password CLI is not signed in")
            print("\n📝 To sign in to 1Password, run this command in your terminal:")
            flag_str = f" --account {account}" if account else ""
            print(f"\n   eval $(op signin{flag_str})")
            print("\nThen run this script again.")
            print("\n💡 Tip: 1Password CLI sessions expire after 30 minutes of inactivity.")
            sys.exit(1)

        item_ref = os.getenv('ONEPASSWORD_NHS_ITEM', 'NHS Login')
        email = None
        password = None

        if item_ref.startswith('op://'):
            # Parse individual fields using secret references
            for field in ['username', 'email']:
                base_ref = '/'.join(item_ref.split('/')[:-1])
                ref = f"{base_ref}/{field}"
                res = subprocess.run(["op", "read", ref] + account_flag, capture_output=True, text=True)
                if res.returncode == 0:
                    email = res.stdout.strip()
                    break

            # Get password
            base_ref = '/'.join(item_ref.split('/')[:-1])
            pass_ref = f"{base_ref}/password"
            res = subprocess.run(["op", "read", pass_ref] + account_flag, capture_output=True, text=True)
            if res.returncode == 0:
                password = res.stdout.strip()
        else:
            # Get full item by name or UUID
            res = subprocess.run(["op", "item", "get", item_ref, "--format=json"] + account_flag, capture_output=True, text=True)
            if res.returncode == 0:
                try:
                    item = json.loads(res.stdout)
                    for field in item.get('fields', []):
                        val = field.get('value')
                        label = field.get('label', '') or ''
                        ftype = field.get('type', '') or ''

                        if val and '@' in val:
                            email = val
                        elif ftype == 'CONCEALED' or (label and label.lower() == 'password'):
                            password = val
                        elif label and any(x in label.lower() for x in ['username', 'email', 'e-mail']):
                            if not email:
                                email = val

                    # Try designated fields fallback
                    if not email:
                        for f in item.get('fields', []):
                            if f.get('purpose') == 'USERNAME':
                                email = f.get('value')
                                break
                    if not password:
                        for f in item.get('fields', []):
                            if f.get('purpose') == 'PASSWORD':
                                password = f.get('value')
                                break
                except Exception as e:
                    print(f"Error parsing JSON from 1Password item: {e}")
                    sys.exit(1)
            else:
                print(f"Error fetching from 1Password: {res.stderr}")
                print(f"Make sure you have an item named '{item_ref}' in 1Password")
                sys.exit(1)

        if not email or not password:
            print("Error: Could not extract email and password from 1Password item")
            sys.exit(1)

        return {"email": email, "password": password}

    def setup_download_directory(self):
        os.makedirs(self.download_dir, exist_ok=True)

    def check_rate_limit_lock(self):
        lockfile_path = os.path.join(self.download_dir, '.otp_rate_limit_lock')
        if os.path.exists(lockfile_path):
            try:
                with open(lockfile_path, 'r') as f:
                    lock_data = json.load(f)
                unlock_time_str = lock_data.get('unlock_at')
                if unlock_time_str:
                    unlock_time = datetime.fromisoformat(unlock_time_str)
                    if datetime.now() < unlock_time:
                        remaining_seconds = (unlock_time - datetime.now()).total_seconds()
                        remaining_minutes = int(re.sub(r'\.0$', '', str(round(remaining_seconds / 60.0)))) or 1

                        print("\n" + "="*60)
                        print("⚠️  OTP RATE LIMIT STILL IN EFFECT")
                        print("="*60)
                        print("\nA previous attempt hit the OTP rate limit.")
                        print(f"You must wait {remaining_minutes} more minutes before trying again.")
                        print(f"Unlock time: {unlock_time.strftime('%H:%M:%S')}")
                        print("\nExiting to prevent another rate limit...")
                        sys.exit(1)
                    else:
                        os.remove(lockfile_path)
                        print("✓ Previous rate limit has expired, continuing...")
            except Exception:
                try:
                    os.remove(lockfile_path)
                except Exception:
                    pass

    def load_download_history(self):
        self.download_history_file = os.path.join(self.download_dir, 'download_history.json')
        if os.path.exists(self.download_history_file):
            try:
                with open(self.download_history_file, 'r') as f:
                    self.download_history = json.load(f)
                print(f"✓ Loaded download history with {len(self.download_history)} entries")
            except Exception as e:
                print(f"Warning: Could not load download history: {e}")
                self.download_history = {}
        else:
            print("No download history found - starting fresh")

    def save_download_history(self):
        try:
            with open(self.download_history_file, 'w') as f:
                json.dump(self.download_history, f, indent=2)
        except Exception as e:
            print(f"Warning: Could not save download history: {e}")

    def document_already_downloaded(self, document_id, document_title, document_date):
        key = self.generate_document_key(document_id, document_title, document_date)
        return key in self.download_history

    def record_document_download(self, document_id, document_title, document_date, filename):
        key = self.generate_document_key(document_id, document_title, document_date)
        self.download_history[key] = {
            "title": document_title,
            "date": document_date,
            "filename": filename,
            "downloaded_at": datetime.now().isoformat(),
            "id": document_id
        }
        self.save_download_history()

    def generate_document_key(self, document_id, title, date):
        if document_id and document_id.strip():
            return f"doc_{document_id.strip()}"
        else:
            content = f"{title}_{date}".lower()
            content = re.sub(r'\s+', '_', content)
            h = hashlib.md5(content.encode('utf-8')).hexdigest()
            return f"doc_{h[0:13]}"

    def setup_driver(self):
        options = Options()
        options.add_argument('--disable-blink-features=AutomationControlled')

        # Chrome preferences
        prefs = {
            'download.prompt_for_download': False,
            'download.default_directory': self.download_dir,
            'credentials_enable_service': False,
            'profile.password_manager_enabled': False,
            'profile.password_manager_leak_detection': False,
            'autofill.profile_enabled': False,
            'autofill.credit_card_enabled': False,
            'profile.default_content_setting_values.notifications': 2
        }
        options.add_experimental_option('prefs', prefs)

        # Disable extra elements
        options.add_argument('--disable-save-password-bubble')
        options.add_argument('--disable-autofill-keyboard-accessory-view')
        options.add_argument('--disable-features=WebAuthn')
        options.add_argument('--disable-web-security')
        options.add_argument('--incognito')

        self.driver = webdriver.Chrome(options=options)
        self.wait = WebDriverWait(self.driver, 30)

    def login(self):
        print("Starting NHS login process...")
        print("⚠️  Note: All credentials stay on your local machine only")

        if self.use_1password:
            creds = self.get_1password_credentials()
            email = creds["email"]
            password = creds["password"]
        else:
            email = os.getenv('NHS_EMAIL')
            password = os.getenv('NHS_PASSWORD')

        if not email or not password:
            print("Error: Missing email or password")
            sys.exit(1)

        # Start from NHS homepage
        print("Navigating to NHS homepage...")
        self.driver.get('https://www.nhs.uk')
        time.sleep(2)

        # Cookie consent on homepage
        self.handle_cookie_consent()
        time.sleep(1)

        # My Account link
        try:
            my_account_selectors = [
                'a.nhsuk-account__login--link',
                'a[href*="/nhs-app/account/"]',
                '.nhsuk-account__login a'
            ]

            my_account_link = None
            for selector in my_account_selectors:
                try:
                    elem = self.driver.find_element(By.CSS_SELECTOR, selector)
                    if elem and elem.is_displayed():
                        my_account_link = elem
                        print("Clicking 'My account' link...")
                        my_account_link.click()
                        time.sleep(2)
                        break
                except Exception:
                    pass

            if not my_account_link:
                try:
                    elem = self.driver.find_element(By.XPATH, "//a[contains(text(), 'My account')]")
                    if elem and elem.is_displayed():
                        print("Clicking 'My account' link (XPath)...")
                        elem.click()
                        time.sleep(2)
                except Exception:
                    pass
        except Exception as e:
            print(f"Could not find My Account link: {e}")
            print("Trying alternate route...")

        # Click Continue to NHS login button
        try:
            continue_button = self.wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, 'a.nhsuk-button--login[href*="auth/redirect"]')))
            print("Clicking 'Continue to NHS login' button...")
            continue_button.click()
            time.sleep(2)
        except Exception:
            print("Navigating directly to login page...")
            self.driver.get('https://www.nhs.uk/auth/redirect?target=https://www.nhsapp.service.nhs.uk/patient')
            time.sleep(2)

        # Handle cookie consent if it appears
        self.handle_cookie_consent()

        # NHS App login continue
        if 'nhsapp.service.nhs.uk/login' in self.driver.current_url:
            try:
                continue_button = self.wait.until(EC.element_to_be_clickable((By.ID, 'viewInstructionsButton')))
                print("Clicking Continue button on NHS App login page...")
                continue_button.click()
                time.sleep(1)
            except Exception:
                try:
                    continue_button = self.driver.find_element(By.CSS_SELECTOR, 'button.Login_continueWithNhsLogin_OUNXI')
                    continue_button.click()
                    time.sleep(1)
                except Exception:
                    print("Could not find Continue button on NHS App login page")

        # Email entry page
        print("Waiting for email entry page...")
        print("⚠️  If Chrome shows a passkey popup, please click 'Cancel' manually")
        print("Waiting up to 60 seconds for passkey popup to be cancelled...")

        email_field = None
        start_time = time.time()
        while (time.time() - start_time) < 60:
            for fid in ['user-email', 'email']:
                try:
                    elem = self.driver.find_element(By.ID, fid)
                    if elem and elem.is_displayed():
                        email_field = elem
                        print(f"✓ Email field found after {round(time.time() - start_time)} seconds")
                        break
                except Exception:
                    pass
            if email_field:
                break
            time.sleep(0.5)

        if not email_field or not email_field.is_displayed():
            print("❌ Email field not found after 60 seconds")
            print("The passkey popup may still be blocking the page")
            raise RuntimeError("Could not find email field")

        try:
            print("Entering email...")
            email_field.send_keys(email)
            time.sleep(2)

            submit_selectors = [
                'button[type="submit"]',
                'button.nhsuk-button',
                'button[class*="submit"]',
                'button[class*="continue"]'
            ]

            continue_clicked = False
            for selector in submit_selectors:
                try:
                    buttons = self.driver.find_elements(By.CSS_SELECTOR, selector)
                    for btn in buttons:
                        if btn.is_displayed() and 'continue' in btn.text.lower():
                            print("Clicking Continue button after email...")
                            btn.click()
                            continue_clicked = True
                            break
                    if continue_clicked:
                        break
                except Exception:
                    pass
            time.sleep(2)
        except Exception as e:
            print(f"Error entering email: {e}")
            print(f"Current URL: {self.driver.current_url}")
            raise e

        print("Waiting for next page after email submission...")
        time.sleep(3)

        max_attempts = 5
        attempt = 0
        while attempt < max_attempts:
            attempt += 1
            print(f"Attempt {attempt}: Current URL: {self.driver.current_url}")

            page_src = self.driver.page_source
            if 'passkey-login-failed' in self.driver.current_url or 'There was a problem' in page_src or 'What do you want to do?' in page_src:
                print("Found passkey failure page, handling it...")
                self.handle_passkey_prompts()
                time.sleep(2)

            if 'log-in-password' in self.driver.current_url or self.page_has_element(By.ID, 'password-input') or self.page_has_element(By.ID, 'password'):
                print("Found password page!")
                self.enter_password(password)
                break

            if 'enter-email' in self.driver.current_url:
                print("Still on email page, looking for Continue button...")
                try:
                    buttons = self.driver.find_elements(By.TAG_NAME, 'button')
                    for b in buttons:
                        if b.is_displayed() and 'continue' in b.text.lower():
                            print("Found and clicking Continue button again...")
                            b.click()
                            break
                except Exception:
                    pass

            time.sleep(2)

        if attempt >= max_attempts:
            print(f"Failed to reach password page after {max_attempts} attempts")
            print(f"Final URL: {self.driver.current_url}")

        # Check MFA
        if self.page_has_element(By.ID, 'otp-input') or self.page_has_element(By.CSS_SELECTOR, "input[data-qa='otp-input']"):
            self.handle_mfa()
        else:
            print("No MFA required, continuing...")

        self.verify_login_success()

    def handle_cookie_consent(self):
        try:
            accept_button = self.driver.find_element(By.ID, 'nhsuk-cookie-banner__link_accept_analytics')
            if accept_button and accept_button.is_displayed():
                print("Accepting analytics cookies...")
                accept_button.click()
                time.sleep(1)
                return
        except Exception:
            pass

        cookie_texts = [
            "I'm OK with analytics cookies",
            "Accept all cookies",
            "Accept cookies"
        ]

        for text in cookie_texts:
            try:
                elements = self.driver.find_elements(By.XPATH, f"//button[contains(text(), '{text}')]")
                for element in elements:
                    if element.is_displayed():
                        print(f"Accepting cookies: '{text}'")
                        element.click()
                        time.sleep(1)
                        return
            except Exception:
                pass

    def handle_passkey_prompts(self):
        print("Checking for passkey prompts...")
        time.sleep(1)

        page_src = self.driver.page_source
        if 'There was a problem' in page_src or 'We were unable to authenticate you' in page_src or 'What do you want to do?' in page_src or 'Log in using my password instead' in page_src:
            print(f"Found passkey authentication page - selecting password login... Current URL: {self.driver.current_url}")
            time.sleep(1)

            password_selected = False

            # 1. By ID
            try:
                radio = self.driver.find_element(By.ID, 'log-in-with-password')
                self.driver.execute_script("arguments[0].scrollIntoView(true);", radio)
                radio.click()
                print("✓ Selected password option by ID")
                password_selected = True
            except Exception as e:
                pass

            # 2. By Label click
            if not password_selected:
                try:
                    label = self.driver.find_element(By.CSS_SELECTOR, 'label[for="log-in-with-password"]')
                    self.driver.execute_script("arguments[0].scrollIntoView(true);", label)
                    label.click()
                    print("✓ Selected password option by label")
                    password_selected = True
                except Exception:
                    pass

            # 3. By JS
            if not password_selected:
                try:
                    self.driver.execute_script("document.getElementById('log-in-with-password').click();")
                    print("✓ Selected password option by JavaScript")
                    password_selected = True
                except Exception:
                    pass

            if not password_selected:
                print("❌ Failed to select password option")

            time.sleep(0.5)

            # Click continue
            continue_clicked = False
            # Method 1
            try:
                continue_btn = self.driver.find_element(By.CSS_SELECTOR, "button[data-qa='passkey-failed-continue-button']")
                self.driver.execute_script("arguments[0].scrollIntoView(true);", continue_btn)
                continue_btn.click()
                print("✓ Clicked Continue button by data-qa")
                continue_clicked = True
                time.sleep(1)
            except Exception:
                pass

            # Method 2
            if not continue_clicked:
                try:
                    continue_btn = self.driver.find_element(By.CSS_SELECTOR, 'button[type="submit"]')
                    self.driver.execute_script("arguments[0].scrollIntoView(true);", continue_btn)
                    continue_btn.click()
                    print("✓ Clicked Continue button by type=submit")
                    continue_clicked = True
                    time.sleep(1)
                except Exception:
                    pass

            # Method 3
            if not continue_clicked:
                try:
                    continue_btn = self.driver.find_element(By.XPATH, "//button[contains(text(), 'Continue')]")
                    self.driver.execute_script("arguments[0].scrollIntoView(true);", continue_btn)
                    continue_btn.click()
                    print("✓ Clicked Continue button by text")
                    continue_clicked = True
                    time.sleep(1)
                except Exception:
                    pass

            if not continue_clicked:
                print("❌ Failed to click Continue button")
            return

        # Original dismiss selectors
        passkey_dismiss_texts = ["Use password", "Continue with password", "Skip", "Not now"]
        for text in passkey_dismiss_texts:
            for tag in ["button", "a"]:
                try:
                    elements = self.driver.find_elements(By.XPATH, f"//{tag}[contains(text(), '{text}')]")
                    for element in elements:
                        if element.is_displayed():
                            print("Dismissing passkey prompt...")
                            element.click()
                            time.sleep(1)
                            return
                except Exception:
                    pass

    def enter_password(self, password):
        print("Entering password...")
        password_field = None
        try:
            password_field = self.wait.until(EC.presence_of_element_located((By.ID, 'password-input')))
            print("Found password field by id 'password-input'")
        except Exception:
            try:
                password_field = self.driver.find_element(By.ID, 'password')
                print("Found password field by id 'password'")
            except Exception:
                password_field = self.driver.find_element(By.CSS_SELECTOR, "input[data-qa='password-input']")
                print("Found password field by data-qa")

        password_field.send_keys(password)
        print("Password entered")

        submit_button = None
        try:
            submit_button = self.driver.find_element(By.CSS_SELECTOR, "button[data-qa='enter-password-submit-button']")
            print("Found Continue button by data-qa")
        except Exception:
            submit_button = self.driver.find_element(By.CSS_SELECTOR, 'button[type="submit"]')
            print("Found Continue button by type=submit")

        print("Clicking Continue button...")
        submit_button.click()
        time.sleep(2)

    def handle_mfa(self):
        print("\n⚠️  MFA code required!")
        print("A 6-digit security code has been sent to your mobile phone.")

        if not sys.stdin.isatty():
            print("❌ Not running in an interactive terminal. Cannot read MFA code.")
            print("Please run this script directly in your terminal.")
            sys.exit(1)

        mfa_code = None
        print("Please enter the 6-digit code: ", end="", flush=True)

        start_time = time.time()
        while (time.time() - start_time) < 120:
            import select
            rlist, _, _ = select.select([sys.stdin], [], [], 1)
            if rlist:
                mfa_code = sys.stdin.readline().strip()
                if re.match(r'^\d{6}$', mfa_code):
                    break
                else:
                    print("Invalid code. Please enter exactly 6 digits.")
                    print("Please enter the 6-digit code: ", end="", flush=True)

        if not mfa_code or not re.match(r'^\d{6}$', mfa_code):
            print("\n❌ Timeout or invalid MFA code entry.")
            raise RuntimeError("MFA code entry timeout")

        mfa_field = None
        try:
            mfa_field = self.driver.find_element(By.ID, 'otp-input')
            print("Found MFA field by id 'otp-input'")
        except Exception:
            try:
                mfa_field = self.driver.find_element(By.CSS_SELECTOR, "input[data-qa='otp-input']")
                print("Found MFA field by data-qa")
            except Exception:
                raise RuntimeError("Could not find MFA input field")

        mfa_field.send_keys(mfa_code)
        print("Entered MFA code")

        submit_button = None
        try:
            submit_button = self.driver.find_element(By.CSS_SELECTOR, "button[data-qa='otp-submit']")
            print("Found Continue button by data-qa")
        except Exception:
            submit_button = self.driver.find_element(By.CSS_SELECTOR, 'button[type="submit"]')
            print("Found Continue button by type=submit")

        print("Clicking Continue...")
        submit_button.click()
        time.sleep(3)

        page_src = self.driver.page_source
        if "You cannot continue" in page_src and "too many times" in page_src:
            print("\n❌ Too many security code attempts!")
            print("You must wait up to 15 minutes before trying again.")
            print("\nThis is an NHS security measure. Please:")
            print("1. Wait 15 minutes")
            print("2. Try running the script again")
            raise RuntimeError("Too many MFA attempts - please wait 15 minutes")

    def verify_login_success(self):
        print("Verifying login...")
        time.sleep(3)

        if 'otp-requests-exceeded' in self.driver.current_url:
            self.handle_otp_rate_limit()
            return

        page_src = self.driver.page_source
        if "You cannot continue" in page_src and "too many times" in page_src:
            print("\n❌ Too many security code attempts!")
            print("You must wait up to 15 minutes before trying again.")
            raise RuntimeError("Too many MFA attempts - please wait 15 minutes")

        if '/error' in self.driver.current_url or 'Something went wrong' in self.driver.title:
            print("❌ Login failed - error page detected")
            print(f"URL: {self.driver.current_url}")
            print(f"Title: {self.driver.title}")
            raise RuntimeError("Login failed with error page. Please try again.")

        max_attempts = 3
        attempt = 0
        while attempt < max_attempts:
            attempt += 1
            print(f"Login verification attempt {attempt}")

            current_url = self.driver.current_url
            page_src = self.driver.page_source

            if '/error' in current_url or 'Something went wrong' in self.driver.title:
                raise RuntimeError("Login failed - reached error page")

            if "Access your NHS services" in page_src:
                print("Found 'Access your NHS services' page")
                try:
                    continue_button = self.driver.find_element(By.ID, 'viewInstructionsButton')
                    print("Clicking Continue button...")
                    continue_button.click()
                    time.sleep(3)
                except Exception:
                    try:
                        continue_button = self.driver.find_element(By.CSS_SELECTOR, 'button.Login_continueWithNhsLogin_OUNXI')
                        continue_button.click()
                        time.sleep(3)
                    except Exception as e:
                        print(f"Could not find Continue button on NHS services page: {e}")
            time.sleep(2)

            if 'nhsapp.service.nhs.uk/patient' in self.driver.current_url or 'nhsapp.service.nhs.uk/home' in self.driver.current_url:
                break

        if 'assertedLoginIdentity' in self.driver.current_url:
            print("Cleaning up URL with auth parameters...")
            self.driver.get('https://www.nhsapp.service.nhs.uk/patient/')
            time.sleep(3)

        nhs_number = os.getenv('NHS_NUMBER')
        page_src = self.driver.page_source
        nhs_number_no_spaces = nhs_number.replace(' ', '') if nhs_number else ""

        if (nhs_number and (nhs_number in page_src or nhs_number_no_spaces in page_src)) or \
           any(x in page_src for x in ["Good morning", "Good afternoon", "Good evening", "Services", "Your health"]):
            print("✓ Login successful!")
            print(f"✓ Current URL: {self.driver.current_url}")
            if nhs_number and (nhs_number in page_src or nhs_number_no_spaces in page_src):
                print(f"✓ Found NHS number: {nhs_number}")
        else:
            print("⚠️  Warning: Could not fully verify login")
            print(f"Current URL: {self.driver.current_url}")
            print(f"Page title: {self.driver.title}")

    def page_has_element(self, method, locator):
        try:
            self.driver.find_element(method, locator)
            return True
        except NoSuchElementException:
            return False

    def handle_otp_rate_limit(self):
        print("\n" + "="*60)
        print("❌ OTP RATE LIMIT DETECTED")
        print("="*60)
        print("\nYou have exceeded the number of allowed security code requests.")
        print("The NHS requires you to wait before trying again.")
        print("\nThe script will now wait for 15 minutes...")
        print(f"Time started: {datetime.now().strftime('%H:%M:%S')}")

        lockfile_path = os.path.join(self.download_dir, '.otp_rate_limit_lock')
        with open(lockfile_path, 'w') as f:
            json.dump({
                "locked_at": datetime.now().isoformat(),
                "unlock_at": (datetime.now() + timedelta(minutes=15)).isoformat()
            }, f)

        for minute in range(15):
            remaining = 15 - minute
            print(f"\r⏳ Waiting... {remaining} minutes remaining     ", end="", flush=True)
            time.sleep(60)

        print(f"\n\n✓ 15 minute wait completed!")
        print(f"Time now: {datetime.now().strftime('%H:%M:%S')}")

        if os.path.exists(lockfile_path):
            os.remove(lockfile_path)

        print("\nPlease run the script again to retry.")
        print("The rate limit should now be cleared.")
        raise RuntimeError("OTP rate limit - 15 minute wait completed. Please run the script again.")

    def navigate_to_gp_records(self):
        print("Navigating to GP records...")
        time.sleep(2)

        try:
            gp_record_link = None
            selectors = [
                (By.CSS_SELECTOR, "li[data-qa='home-panel-link-gp-medical-records'] a"),
                (By.CSS_SELECTOR, "a[href='/patient/health-records/gp-medical-record']"),
                (By.XPATH, "//a[contains(text(), 'GP health record')]")
            ]
            for method, locator in selectors:
                try:
                    elem = self.driver.find_element(method, locator)
                    if elem:
                        gp_record_link = elem
                        print(f"Found GP health record link by {method} {locator}")
                        gp_record_link.click()
                        time.sleep(2)
                        break
                except Exception:
                    pass
            if not gp_record_link:
                print("Could not find GP health record link")
                print(f"Current URL: {self.driver.current_url}")
                return False
        except Exception as e:
            print(f"Could not navigate to GP health records: {e}")
            return False

        page_src = self.driver.page_source
        if "Important" in page_src and "Your record may contain sensitive information" in page_src:
            print("Found GP records consent page")
            try:
                continue_btn = self.driver.find_element(By.CSS_SELECTOR, "button[data-qa='nhsuk-continue-button']")
                print("Clicking Continue on consent page...")
                continue_btn.click()
                time.sleep(2)
            except Exception:
                try:
                    continue_btn = self.driver.find_element(By.XPATH, "//button[text()='Continue']")
                    continue_btn.click()
                    time.sleep(2)
                except Exception as e:
                    print(f"Could not find Continue button on consent page: {e}")
            print("Waiting for page to fully load...")
            time.sleep(2)

        page_src = self.driver.page_source
        if "Your GP health record" in page_src or "NHS number:" in page_src:
            print("✓ Successfully navigated to GP health record page")
            print(f"Current URL: {self.driver.current_url}")

            nhs_number = os.getenv('NHS_NUMBER')
            if nhs_number:
                nhs_no_spaces = nhs_number.replace(' ', '')
                if nhs_no_spaces in page_src.replace(' ', ''):
                    print(f"✓ NHS number verified: {nhs_number}")
            return True
        else:
            print("Warning: May not be on GP records page")
            print(f"Current URL: {self.driver.current_url}")
            return False

    def download_records(self):
        print("Starting record downloads...")
        time.sleep(3)

        all_sections = [
            {"name": "Documents", "href": "documents", "data_purpose": "documents"},
            {"name": "Consultations and events", "href": "events", "data_purpose": "events"},
            {"name": "Test results", "href": "test-results-v2", "data_purpose": "test-results"}
        ]

        sections = all_sections
        sections_opt = self.options.get("sections", [])
        if sections_opt:
            selected = sections_opt
            sections = [s for s in all_sections if any(x.lower() in s["name"].lower() for x in selected)]

        if not sections:
            print(f"No matching sections found for: {', '.join(sections_opt)}")
            return

        print(f"Will download: {', '.join(s['name'] for s in sections)}")

        for section in sections:
            print("\n" + "="*50)
            print(f"Processing: {section['name']}")
            print("="*50)

            try:
                section_link = None

                # 1. By data-purpose
                try:
                    section_link = self.driver.find_element(By.CSS_SELECTOR, f"li[data-purpose='{section['data_purpose']}'] a")
                    print("Found link by data-purpose")
                except Exception:
                    pass

                # 2. By href
                if not section_link:
                    try:
                        section_link = self.driver.find_element(By.CSS_SELECTOR, f"a[href*='{section['href']}']")
                        print("Found link by href")
                    except Exception:
                        pass

                # 3. By Span Text
                if not section_link:
                    try:
                        section_link = self.driver.find_element(By.XPATH, f"//a[.//span[contains(text(), '{section['name']}')]]")
                        print("Found link by span text")
                    except Exception:
                        pass

                # 4. By Link Text
                if not section_link:
                    try:
                        section_link = self.driver.find_element(By.LINK_TEXT, section['name'])
                        print("Found link by link text")
                    except Exception:
                        pass

                if section_link:
                    print(f"Clicking on {section['name']} link...")
                    self.driver.execute_script("arguments[0].scrollIntoView(true);", section_link)
                    time.sleep(1)
                    section_link.click()
                    time.sleep(3)

                    if section["name"] == "Test results":
                        self.download_test_results()
                    elif section["name"] == "Consultations and events":
                        self.download_consultations()
                    elif section["name"] == "Documents":
                        self.download_documents()

                    print("Navigating back to GP records page...")
                    if section["name"] == "Test results":
                        self.driver.get('https://www.nhsapp.service.nhs.uk/patient/health-records/gp-medical-record')
                        time.sleep(3)
                    else:
                        self.driver.back()
                        time.sleep(3)
                else:
                    print(f"❌ Could not find {section['name']} link")

            except Exception as e:
                print(f"Error processing {section['name']}: {e}")

        print("\n✓ Finished processing all sections")

    def download_test_results(self):
        print("Downloading test results...")
        try:
            all_test_results = []
            time.sleep(2)

            if self.options.get("verbose", False):
                print(f"Current URL: {self.driver.current_url}")
                print(f"Page title: {self.driver.title}")

            current_year = None
            try:
                sub_heading = self.driver.find_element(By.CSS_SELECTOR, "p[data-qa='page-sub-heading']")
                m = re.search(r'Showing results from (\d{4})', sub_heading.text)
                if m:
                    current_year = m.group(1)
                    print(f"Currently viewing results from {current_year}")
            except Exception:
                print("Could not determine current year")

            print("\nProcessing main test results page...")
            results = self.extract_test_results_from_page()
            print(f"Found {len(results)} test results on main page")
            all_test_results.extend(results)

            # Check view all older results
            try:
                view_all_link = self.driver.find_element(By.CSS_SELECTOR, "div#view-older-results a")
                if view_all_link and view_all_link.is_displayed():
                    print("\nFound 'View all test results' link - clicking to access other years...")
                    view_all_link.click()
                    time.sleep(2)
                    self.process_test_results_by_year(all_test_results)
                else:
                    print("View all test results link found but not displayed")
            except Exception:
                print("No 'View all test results' link found - only current year available")

            print(f"\n✓ Extracted {len(all_test_results)} test results in total")
            self.save_test_results_data(all_test_results)
        except Exception as e:
            print(f"Error in download_test_results: {e}")

    def extract_test_results_from_page(self):
        results = []
        try:
            groups = self.driver.find_elements(By.CSS_SELECTOR, "section[data-qa='test-results-group']")

            if not groups:
                print("Checking for year-specific test results page...")
                month_groups = self.driver.find_elements(By.CSS_SELECTOR, "div[data-purpose='record-item']")

                if month_groups:
                    print(f"Found {len(month_groups)} month groups in year view")
                    for group_index in range(len(month_groups)):
                        try:
                            # Re-find month group to avoid stales
                            current_month_groups = self.driver.find_elements(By.CSS_SELECTOR, "div[data-purpose='record-item']")
                            if group_index >= len(current_month_groups):
                                break
                            month_group = current_month_groups[group_index]

                            try:
                                month_heading = month_group.find_element(By.CSS_SELECTOR, "h3[data-purpose='record-group-header']").text
                            except Exception:
                                month_heading = "Unknown Month"

                            test_cards = month_group.find_elements(By.CSS_SELECTOR, "li[data-qa='test-results-card']")
                            print(f"Found {len(test_cards)} test results in {month_heading}")

                            # Extract basic test info to avoid early stale issues
                            test_info = []
                            for card_index, card in enumerate(test_cards):
                                try:
                                    link = card.find_element(By.TAG_NAME, "a")
                                    test_url = link.get_attribute("href")
                                    name_elem = card.find_element(By.CSS_SELECTOR, "span[data-qa='test-result-name']")
                                    test_name = name_elem.text.strip()
                                    date_elem = card.find_element(By.CSS_SELECTOR, "p[data-qa='test-result-date']")
                                    test_date = date_elem.text.strip()

                                    test_info.append({
                                        "name": test_name,
                                        "date": test_date,
                                        "url": test_url,
                                        "month_group": month_heading,
                                        "index": card_index
                                    })
                                except Exception as e:
                                    print(f"Error extracting test info at index {card_index}: {e}")

                            print(f"Extracted info for {len(test_info)} tests")

                            # Process details
                            for test in test_info:
                                try:
                                    details = {}
                                    if not self.options.get("skip_details", False):
                                        # Re-find the group and card to avoid stale element
                                        refreshed_groups = self.driver.find_elements(By.CSS_SELECTOR, "div[data-purpose='record-item']")
                                        if group_index < len(refreshed_groups):
                                            refreshed_group = refreshed_groups[group_index]
                                            refreshed_cards = refreshed_group.find_elements(By.CSS_SELECTOR, "li[data-qa='test-results-card']")
                                            if test["index"] < len(refreshed_cards):
                                                card = refreshed_cards[test["index"]]
                                                link = card.find_element(By.TAG_NAME, "a")

                                                print(f"Processing: {test['name']} - {test['date']}")
                                                link.click()
                                                time.sleep(2)
                                                details = self.extract_individual_test_result()
                                                self.driver.back()
                                                time.sleep(2)
                                    else:
                                        print(f"Found: {test['name']} - {test['date']} (skipping details)")

                                    results.append({
                                        "name": test["name"],
                                        "date": test["date"],
                                        "month_group": test["month_group"],
                                        "url": test["url"],
                                        "details": details
                                    })
                                except Exception as e:
                                    print(f"Error processing test '{test['name']}': {e}")
                                    try:
                                        self.driver.back()
                                    except Exception:
                                        pass
                                    time.sleep(2)
                                    results.append({
                                        "name": test["name"],
                                        "date": test["date"],
                                        "month_group": test["month_group"],
                                        "url": test["url"],
                                        "details": {}
                                    })
                        except Exception as e:
                            print(f"Error processing month group {group_index}: {e}")
                else:
                    print("No month groups found, looking for individual cards...")
                    cards = self.driver.find_elements(By.CSS_SELECTOR, "li.nhsapp-card[data-qa='test-result-card']")
                    if not cards:
                        print("No test result cards found on this page")
                        return results

                    print(f"Found {len(cards)} test result cards")
                    for index in range(len(cards)):
                        try:
                            # Re-find cards
                            refreshed_cards = self.driver.find_elements(By.CSS_SELECTOR, "li.nhsapp-card[data-qa='test-result-card']")
                            if index >= len(refreshed_cards):
                                break
                            card = refreshed_cards[index]

                            link = card.find_element(By.CSS_SELECTOR, "a.nhsapp-card__link")
                            test_name = link.text.strip()
                            test_url = link.get_attribute("href")

                            date_elem = card.find_element(By.CSS_SELECTOR, "p[data-qa='test-result-date']")
                            test_date = date_elem.text.strip()

                            details = {}
                            if not self.options.get("skip_details", False):
                                print(f"Processing: {test_name} - {test_date}")
                                link.click()
                                time.sleep(2)
                                details = self.extract_individual_test_result()
                                self.driver.back()
                                time.sleep(2)
                            else:
                                print(f"Found: {test_name} - {test_date} (skipping details)")

                            results.append({
                                "name": test_name,
                                "date": test_date,
                                "month_group": "Ungrouped",
                                "url": test_url,
                                "details": details
                            })
                        except Exception as e:
                            print(f"Error processing test result {index + 1}: {e}")
                            try:
                                self.driver.back()
                            except Exception:
                                pass
                            time.sleep(2)
            else:
                for group_index in range(len(groups)):
                    try:
                        refreshed_groups = self.driver.find_elements(By.CSS_SELECTOR, "section[data-qa='test-results-group']")
                        if group_index >= len(refreshed_groups):
                            break
                        group = refreshed_groups[group_index]

                        try:
                            month_heading = group.find_element(By.CSS_SELECTOR, "h2[data-qa='test-results-group-heading']").text
                        except Exception:
                            month_heading = "Unknown"

                        cards = group.find_elements(By.CSS_SELECTOR, "li.nhsapp-card[data-qa='test-result-card']")
                        print(f"Found {len(cards)} test results in {month_heading}")

                        test_info = []
                        for card_index, card in enumerate(cards):
                            try:
                                link = card.find_element(By.CSS_SELECTOR, "a.nhsapp-card__link")
                                test_name = link.text.strip()
                                test_url = link.get_attribute("href")
                                date_elem = card.find_element(By.CSS_SELECTOR, "p[data-qa='test-result-date']")
                                test_date = date_elem.text.strip()

                                test_info.append({
                                    "name": test_name,
                                    "date": test_date,
                                    "url": test_url,
                                    "month_group": month_heading,
                                    "index": card_index
                                })
                            except Exception as e:
                                print(f"Error extracting test info at index {card_index}: {e}")

                        print(f"Extracted info for {len(test_info)} tests")

                        for test in test_info:
                            try:
                                details = {}
                                if not self.options.get("skip_details", False):
                                    current_groups = self.driver.find_elements(By.CSS_SELECTOR, "section[data-qa='test-results-group']")
                                    if group_index < len(current_groups):
                                        current_group = current_groups[group_index]
                                        current_cards = current_group.find_elements(By.CSS_SELECTOR, "li.nhsapp-card[data-qa='test-result-card']")
                                        if test["index"] < len(current_cards):
                                            card = current_cards[test["index"]]
                                            link = card.find_element(By.CSS_SELECTOR, "a.nhsapp-card__link")

                                            print(f"Processing: {test['name']} - {test['date']}")
                                            link.click()
                                            time.sleep(2)
                                            details = self.extract_individual_test_result()
                                            self.driver.back()
                                            time.sleep(2)
                                else:
                                    print(f"Found: {test['name']} - {test['date']} (skipping details)")

                                results.append({
                                    "name": test["name"],
                                    "date": test["date"],
                                    "month_group": test["month_group"],
                                    "url": test["url"],
                                    "details": details
                                })
                            except Exception as e:
                                print(f"Error processing test '{test['name']}': {e}")
                                try:
                                    self.driver.back()
                                except Exception:
                                    pass
                                time.sleep(2)
                                results.append({
                                    "name": test["name"],
                                    "date": test["date"],
                                    "month_group": test["month_group"],
                                    "url": test["url"],
                                    "details": {}
                                })
                    except Exception as e:
                        print(f"Error processing group {group_index}: {e}")
        except Exception as e:
            print(f"Error extracting test results: {e}")

        return results

    def extract_individual_test_result(self):
        details = {}
        try:
            table_rows = self.driver.find_elements(By.CSS_SELECTOR, "tr#testResultData")
            for row in table_rows:
                try:
                    cells = row.find_elements(By.TAG_NAME, "td")
                    if len(cells) >= 2:
                        key = cells[0].text.strip()
                        value = cells[1].text.strip()
                        details[key] = value
                except Exception:
                    pass

            try:
                result_span = self.driver.find_element(By.CSS_SELECTOR, "span[data-qa='result-details']")
                full_text = result_span.text

                # Specimen
                m = re.search(r'Specimen\n(.+?)(?:\n\n|Pathology Investigations)', full_text, re.DOTALL)
                if m:
                    details["Specimen"] = m.group(1).replace('\n', '; ').strip()

                # Pathology Investigations
                m = re.search(r'Pathology Investigations\n(.+?)(?:\n\n|General Information)', full_text, re.DOTALL)
                if m:
                    details["Investigations"] = m.group(1).strip()

                # General Information
                m = re.search(r'General Information\n(.+?)(?:\n\n|Message Recipient)', full_text, re.DOTALL)
                if m:
                    details["General Information"] = m.group(1).replace('\n', '; ').strip()
            except Exception:
                pass
        except Exception as e:
            print(f"Error extracting test details: {e}")

        return details

    def process_test_results_by_year(self, all_test_results):
        try:
            year_links = self.driver.find_elements(By.CSS_SELECTOR, "a.nhsapp-card__link")
            available_years = []

            for link in year_links:
                txt = link.text.strip()
                if re.match(r'^\d{4}$', txt):
                    available_years.append(txt)

            print(f"Found test results for years: {', '.join(available_years)}")

            for year in available_years:
                print(f"\nProcessing year {year}...")
                try:
                    year_link = self.driver.find_element(By.XPATH, f"//a[text()='{year}']")
                    year_link.click()
                    time.sleep(2)

                    results = self.extract_test_results_from_page()
                    all_test_results.extend(results)

                    self.driver.back()
                    time.sleep(2)
                except Exception as e:
                    print(f"Error processing year {year}: {e}")
        except Exception as e:
            print(f"Error processing years: {e}")

    def save_test_results_data(self, test_results):
        json_path = os.path.join(self.download_dir, "test_results.json")
        try:
            with open(json_path, 'w') as f:
                json.dump(test_results, f, indent=2)
            print(f"✓ Saved test results to: {json_path}")
        except Exception as e:
            print(f"Failed to save JSON: {e}")

        csv_path = os.path.join(self.download_dir, "test_results.csv")
        try:
            with open(csv_path, 'w', newline='', encoding='utf-8') as f:
                writer = csv.writer(f)
                writer.writerow([
                    'Date', 'Test Name', 'Month Group', 'Result', 'Follow up action',
                    'Clinician viewed', 'Result type', 'Tests', 'Filed by',
                    'Specimen', 'Investigations', 'General Information'
                ])
                for result in test_results:
                    details = result.get("details", {}) or {}
                    writer.writerow([
                        result.get("date", ""),
                        result.get("name", ""),
                        result.get("month_group", ""),
                        details.get('Result', ''),
                        details.get('Follow up action', ''),
                        details.get('Clinician viewed', ''),
                        details.get('Result type', ''),
                        details.get('Tests', ''),
                        details.get('Filed by', ''),
                        details.get('Specimen', ''),
                        details.get('Investigations', ''),
                        details.get('General Information', '')
                    ])
            print(f"✓ Saved test results to: {csv_path}")
        except Exception as e:
            print(f"Failed to save CSV: {e}")

        print("\nTest Results Summary:")
        print(f"- Total test results: {len(test_results)}")

        test_types = {}
        for result in test_results:
            name = result.get("name", "")
            m = re.match(r'^(.+?)\s*-\s*(.+)', name)
            if m:
                cat = m.group(1)
                test_types[cat] = test_types.get(cat, 0) + 1

        if test_types:
            print("\nTest categories:")
            for cat, count in sorted(test_types.items(), key=lambda x: x[1], reverse=True):
                print(f"  - {cat}: {count}")

    def download_consultations(self):
        print("Downloading consultations and events...")
        try:
            consultations = []
            time.sleep(2)

            cards = self.driver.find_elements(By.CSS_SELECTOR, "div.MedicalRecordCardGroupItem_nhsuk-card-group__item_Kk8X9")
            if not cards:
                print("No consultations found")
                return

            print(f"Found {len(cards)} consultation records")
            for index, card in enumerate(cards):
                try:
                    date_elem = card.find_element(By.CSS_SELECTOR, "p[data-purpose='record-item-header']")
                    date = date_elem.text.strip()

                    detail_elem = card.find_element(By.CSS_SELECTOR, "p[data-purpose='record-item-detail']")
                    detail_text = detail_elem.text.strip()

                    surgery = detail_text
                    surgery_type = ""
                    staff_name = ""
                    staff_role = ""

                    m = re.match(r'^(.+?)\s*\((.+?)\)\s*-\s*(.+?)\s*\((.+?)\)', detail_text)
                    if m:
                        surgery = m.group(1).strip()
                        surgery_type = m.group(2).strip()
                        staff_name = m.group(3).strip()
                        staff_role = m.group(4).strip()

                    entries = []
                    entry_elements = card.find_elements(By.CSS_SELECTOR, "ul.nhsuk-list--bullet li")
                    for entry_elem in entry_elements:
                        entry_text = entry_elem.text.strip()
                        etype = "Unknown"
                        edetails = entry_text
                        ecode = None

                        m_entry = re.match(r'^(.+?)\s*-\s*(.+)', entry_text)
                        if m_entry:
                            etype = m_entry.group(1).strip()
                            edetails = m_entry.group(2).strip()

                            m_code = re.search(r'\(([A-Za-z0-9]+)\)', edetails)
                            if m_code:
                                ecode = m_code.group(1)

                        entries.append({
                            "type": etype,
                            "details": edetails,
                            "code": ecode
                        })

                    consultations.append({
                        "date": date,
                        "surgery": surgery,
                        "surgery_type": surgery_type,
                        "staff_name": staff_name,
                        "staff_role": staff_role,
                        "entries": entries
                    })

                    if (index + 1) % 10 == 0:
                        print(f"Processed {index + 1} consultations...")
                except Exception as e:
                    print(f"Error processing consultation {index + 1}: {e}")

            print(f"\n✓ Extracted {len(consultations)} consultations")
            self.save_consultations_data(consultations)
        except Exception as e:
            print(f"Error in download_consultations: {e}")

    def save_consultations_data(self, consultations):
        json_path = os.path.join(self.download_dir, "consultations_and_events.json")
        try:
            with open(json_path, 'w') as f:
                json.dump(consultations, f, indent=2)
            print(f"✓ Saved consultations to: {json_path}")
        except Exception as e:
            print(f"Failed to save JSON: {e}")

        csv_path = os.path.join(self.download_dir, "consultations_and_events.csv")
        try:
            with open(csv_path, 'w', newline='', encoding='utf-8') as f:
                writer = csv.writer(f)
                writer.writerow(['Date', 'Surgery', 'Surgery Type', 'Staff Name', 'Staff Role', 'Entry Type', 'Entry Details', 'Code'])
                for c in consultations:
                    if not c["entries"]:
                        writer.writerow([
                            c["date"], c["surgery"], c["surgery_type"], c["staff_name"], c["staff_role"], '', '', ''
                        ])
                    else:
                        for entry in c["entries"]:
                            writer.writerow([
                                c["date"], c["surgery"], c["surgery_type"], c["staff_name"], c["staff_role"],
                                entry["type"], entry["details"], entry["code"] or ''
                            ])
            print(f"✓ Saved consultations to: {csv_path}")
        except Exception as e:
            print(f"Failed to save CSV: {e}")

        print("\nConsultations Summary:")
        print(f"- Total consultations: {len(consultations)}")

        known_dates = [c for c in consultations if c["date"] != "Unknown Date"]
        unknown_dates = [c for c in consultations if c["date"] == "Unknown Date"]
        print(f"- With known dates: {len(known_dates)}")
        print(f"- With unknown dates: {len(unknown_dates)}")

        entry_types = {}
        for c in consultations:
            for entry in c["entries"]:
                etype = entry["type"]
                entry_types[etype] = entry_types.get(etype, 0) + 1

        if entry_types:
            print("\nEntry types found:")
            for etype, count in sorted(entry_types.items(), key=lambda x: x[1], reverse=True):
                print(f"  - {etype}: {count}")

    def download_documents(self):
        print("Downloading documents...")
        try:
            processed_count = 0
            skipped_documents = []
            page_number = 1

            while True:
                try:
                    doc_container = self.wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "div.nhsuk-grid-column-full ul")))
                    doc_items = doc_container.find_elements(By.CSS_SELECTOR, "li.MenuItem_listMenuItem_iXt37")
                except Exception as e:
                    print(f"Could not find document list: {e}")
                    break

                if not doc_items:
                    print(f"No documents found on page {page_number}")
                    break

                print(f"\nPage {page_number}: Found {len(doc_items)} documents")

                for index in range(len(doc_items)):
                    title_text = "Unknown document"
                    try:
                        # Re-find to avoid stales
                        doc_container = self.driver.find_element(By.CSS_SELECTOR, "div.nhsuk-grid-column-full ul")
                        current_items = doc_container.find_elements(By.CSS_SELECTOR, "li.MenuItem_listMenuItem_iXt37")

                        if index >= len(current_items):
                            print("Document list changed, skipping remaining items")
                            break

                        current_item = current_items[index]

                        title_span = current_item.find_element(By.CSS_SELECTOR, "span[aria-label]")
                        title_text = title_span.get_attribute("aria-label")

                        link = current_item.find_element(By.TAG_NAME, "a")
                        doc_url = link.get_attribute("href")
                        doc_id = doc_url.split('/')[-1] if doc_url else ""

                        m_date = re.search(r'(\d{1,2}\s+\w+\s+\d{4})', title_text)
                        doc_date = m_date.group(1) if m_date else "Unknown"

                        if self.document_already_downloaded(doc_id, title_text, doc_date):
                            print(f"\n{index + 1}. Skipping (already downloaded): {title_text}")
                            continue

                        # API upload check
                        try:
                            p_elem = current_item.find_element(By.TAG_NAME, "p")
                            p_text = p_elem.text
                            if "COM/API/" in p_text or "PATIENTUPLOAD" in p_text:
                                print(f"\n{index + 1}. Skipping API error document: {title_text}")
                                print(f"   Reason: Document appears to be an upload error ({p_text})")
                                skipped_documents.append({
                                    "title": title_text,
                                    "reason": "API upload error",
                                    "details": p_text
                                })
                                continue
                        except Exception:
                            pass

                        print(f"\n{index + 1}. Processing: {title_text}")
                        self.driver.execute_script("arguments[0].scrollIntoView(true);", link)
                        time.sleep(0.5)
                        link.click()

                        try:
                            self.wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "div[data-qa='beta-template-page-title']")))
                        except Exception:
                            print("Page load timeout, continuing anyway")
                        time.sleep(1)

                        page_title = ""
                        try:
                            page_title = self.driver.find_element(By.CSS_SELECTOR, "div[data-qa='beta-template-page-title'] h1").text
                        except Exception:
                            pass

                        if "is not available through the NHS App" in page_title:
                            self.handle_unavailable_document(title_text, skipped_documents)
                        else:
                            res = self.download_individual_document(title_text, doc_id, doc_date)
                            if res == "failed":
                                skipped_documents.append({
                                    "title": title_text,
                                    "reason": "Download failed",
                                    "details": "Could not find download or view options"
                                })

                        print("Navigating back to documents list...")
                        self.driver.back()
                        time.sleep(2)

                        if 'documents' not in self.driver.current_url:
                            print("Navigation lost, returning to documents section")
                            try:
                                self.driver.get('https://www.nhsapp.service.nhs.uk/patient/health-records/gp-medical-record/documents')
                                time.sleep(2)
                            except Exception:
                                print("Failed to navigate back to documents")
                                break
                    except Exception as e:
                        print(f"Error processing document {index + 1}: {e}")
                        skipped_documents.append({
                            "title": title_text,
                            "reason": "Processing error",
                            "details": str(e)
                        })
                        try:
                            self.driver.back()
                        except Exception:
                            pass
                        time.sleep(2)

                processed_count += len(doc_items)

                # Pagination
                try:
                    next_button = self.driver.find_element(By.XPATH, "//a[contains(@class, 'nhsuk-pagination__link--next')]")
                    if next_button.is_displayed():
                        print("\nNavigating to next page...")
                        next_button.click()
                        time.sleep(2)
                        page_number += 1
                    else:
                        break
                except Exception:
                    print("\nNo more pages found")
                    break

            print(f"\n✓ Processed {processed_count} documents in total")
            if skipped_documents:
                self.generate_skipped_documents_report(skipped_documents)
        except Exception as e:
            print(f"Error in download_documents: {e}")

    def download_individual_document(self, title_text, doc_id, doc_date):
        try:
            page_title_elem = self.wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "div[data-qa='beta-template-page-title'] h1")))
            full_title = page_title_elem.text

            m_date = re.search(r'(\d{1,2}\s+\w+\s+\d{4})', full_title)
            if m_date:
                formatted_date = self.parse_date_to_filename(m_date.group(1))
            else:
                formatted_date = datetime.now().strftime('%Y-%m-%d')

            doc_type = full_title.split()[0] if full_title.split() else "Document"
            action_menu = self.wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "ul[data-sid='action-list-menu']")))

            try:
                download_btn = action_menu.find_element(By.CSS_SELECTOR, "a#btn_downloadDocument")
                parent_div = download_btn.find_element(By.XPATH, "..")
                file_type_elem = parent_div.find_element(By.CSS_SELECTOR, "p")
                file_extension = file_type_elem.text.replace('(', '').replace(')', '').strip().lower()

                print(f"Found download button for {file_extension.upper()} file")
                filename = self.generate_document_filename(formatted_date, doc_type, file_extension)

                download_btn.click()
                self.wait_for_download_and_rename(filename)
                self.record_document_download(doc_id, title_text, doc_date, filename)
                return "success"
            except NoSuchElementException:
                # View option (likely an image)
                try:
                    view_btn = action_menu.find_element(By.CSS_SELECTOR, "a#btn_viewDocument")
                    print("Found view button - checking for embedded image")
                    view_btn.click()
                    time.sleep(2)

                    img_container = self.wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "div#documentContainer img")))
                    img_src = img_container.get_attribute("src")

                    if img_src and img_src.startswith("data:image/"):
                        m_img = re.match(r'data:image/(\w+);base64,(.+)', img_src)
                        if m_img:
                            img_type = m_img.group(1)
                            img_data = m_img.group(2)

                            filename = self.generate_document_filename(formatted_date, doc_type, img_type)
                            filepath = os.path.join(self.download_dir, filename)

                            with open(filepath, 'wb') as f:
                                f.write(base64.b64decode(img_data))

                            print(f"✓ Saved embedded image: {filename}")
                            self.record_document_download(doc_id, title_text, doc_date, filename)
                            return "success"
                except Exception as e:
                    print(f"Could not process view-only document: {e}")
                    return "failed"
        except Exception as e:
            print(f"Error downloading individual document: {e}")
            return "failed"

    def parse_date_to_filename(self, date_str):
        # Parses "21 July 2025" -> "2025-07-21"
        months = {
            'january': '01', 'february': '02', 'march': '03', 'april': '04',
            'may': '05', 'june': '06', 'july': '07', 'august': '08',
            'september': '09', 'october': '10', 'november': '11', 'december': '12',
            'jan': '01', 'feb': '02', 'mar': '03', 'apr': '04', 'jun': '06',
            'jul': '07', 'aug': '08', 'sep': '09', 'oct': '10', 'nov': '11', 'dec': '12'
        }
        try:
            parts = [p.strip().lower() for p in date_str.split() if p.strip()]
            if len(parts) >= 3:
                day_str = re.sub(r'\D', '', parts[0])
                month_str = parts[1]
                year_str = re.sub(r'\D', '', parts[2])

                if day_str and month_str in months and year_str:
                    day = day_str.zfill(2)
                    month = months[month_str]
                    year = year_str
                    return f"{year}-{month}-{day}"
        except Exception:
            pass
        return datetime.now().strftime('%Y-%m-%d')

    def generate_document_filename(self, date, doc_type, extension):
        unique_id = secrets.token_hex(4)
        return f"{date}_{doc_type.lower()}_{unique_id}.{extension}"

    def wait_for_download_and_rename(self, target_filename):
        download_wait_time = 10
        check_interval = 0.5
        elapsed = 0

        get_files = lambda d: [f for f in os.listdir(d) if os.path.isfile(os.path.join(d, f))]
        original_files = get_files(self.download_dir)

        while elapsed < download_wait_time:
            current_files = get_files(self.download_dir)
            new_files = list(set(current_files) - set(original_files))
            new_files = [f for f in new_files if not f.endswith('.crdownload') and not f.endswith('.tmp')]

            if new_files:
                new_file = new_files[0]
                old_path = os.path.join(self.download_dir, new_file)
                new_path = os.path.join(self.download_dir, target_filename)
                shutil.move(old_path, new_path)
                print(f"✓ Downloaded and renamed to: {target_filename}")
                return

            time.sleep(check_interval)
            elapsed += check_interval

        print("⚠️  Download may have failed or timed out")

    def handle_unavailable_document(self, title_text, skipped_documents):
        print("Document is not available through the NHS App")
        comments = ""
        try:
            comment_section = self.driver.find_element(By.CSS_SELECTOR, "div.nhsuk-u-padding-bottom-3")
            if "Comments" in comment_section.text:
                comment_pre = comment_section.find_element(By.TAG_NAME, "pre")
                comments = comment_pre.text
                print(f"Comments: {comments}")
        except Exception:
            pass

        info_text = ""
        try:
            info_div = self.driver.find_element(By.CSS_SELECTOR, "div#documentInfo p")
            info_text = info_div.text
        except Exception:
            pass

        skipped_documents.append({
            "title": title_text,
            "reason": "Not available through NHS App",
            "details": comments if comments else info_text
        })

    def generate_skipped_documents_report(self, skipped_documents):
        print("\n" + "="*60)
        print("SKIPPED DOCUMENTS SUMMARY")
        print("="*60)
        print(f"Total skipped: {len(skipped_documents)}\n")

        by_reason = {}
        for doc in skipped_documents:
            r = doc["reason"]
            by_reason.setdefault(r, []).append(doc)

        for reason, docs in by_reason.items():
            print(f"\n{reason} ({len(docs)} documents):")
            print("-" * 40)
            for idx, doc in enumerate(docs):
                print(f"{idx + 1}. {doc['title']}")
                if doc["details"]:
                    print(f"   Details: {doc['details']}")

        report_path = os.path.join(self.download_dir, "skipped_documents_report.txt")
        try:
            with open(report_path, 'w') as f:
                f.write("NHS Records Download - Skipped Documents Report\n")
                f.write(f"Generated: {datetime.now()}\n")
                f.write("="*60 + "\n")
                f.write(f"Total skipped: {len(skipped_documents)}\n\n")

                for reason, docs in by_reason.items():
                    f.write(f"\n{reason} ({len(docs)} documents):\n")
                    f.write("-" * 40 + "\n")
                    for idx, doc in enumerate(docs):
                        f.write(f"{idx + 1}. {doc['title']}\n")
                        if doc["details"]:
                            f.write(f"   Details: {doc['details']}\n")
            print(f"\nReport saved to: {report_path}")
        except Exception as e:
            print(f"Failed to write skipped documents report: {e}")

    def run(self):
        try:
            self.login()
            if self.options.get("test_login", False):
                print("\n✅ Login test completed successfully!")
                input("Press Enter to close the browser...")
                return

            if self.navigate_to_gp_records():
                self.download_records()
                print("Downloads completed successfully!")
            else:
                print("Failed to navigate to GP records")
        except Exception as e:
            print(f"Error: {e}")
        finally:
            if self.download_history and not self.options.get("test_login", False):
                self.save_download_history()
            if self.driver:
                self.driver.quit()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="NHS Records Downloader in Python")
    parser.add_argument("-s", "--sections", type=str, help="Comma-separated list of sections to download (documents, consultations, test)")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable verbose output for debugging")
    parser.add_argument("--skip-details", action="store_true", help="Skip downloading individual test result details (faster)")
    parser.add_argument("--test-login", action="store_true", help="Test login only (no downloads)")

    args = parser.parse_args()
    options = {
        "sections": [x.strip() for x in args.sections.split(',')] if args.sections else [],
        "verbose": args.verbose,
        "skip_details": args.skip_details,
        "test_login": args.test_login
    }

    downloader = NHSRecordsDownloader(options)
    downloader.run()
