#!/usr/bin/env python3
import sys
import subprocess
import json
import re
import getpass
import os

def setup_env_file():
    print("NHS Records Downloader - Setup")
    print("=" * 50)
    print()

    env_content = []

    # Ask about 1Password
    use_1password = input("Are you using 1Password CLI? (y/n): ").strip().lower() == 'y'

    if use_1password:
        setup_1password_config(env_content)
    else:
        setup_manual_config(env_content)

    # NHS Number
    nhs_number = None
    while True:
        try:
            val = input("\nEnter your NHS number: ")
        except (KeyboardInterrupt, EOFError):
            print("\nSetup cancelled.")
            sys.exit(1)

        # Remove any spaces or non-digits
        digits_only = re.sub(r'\D', '', val)

        if len(digits_only) != 10:
            print(f"❌ NHS number must be exactly 10 digits (you entered {len(digits_only)})")
            continue

        # Format with spaces after 3rd and 6th digits
        nhs_number = f"{digits_only[0:3]} {digits_only[3:6]} {digits_only[6:10]}"
        print(f"✅ NHS number formatted as: {nhs_number}")
        break

    env_content.append(f"NHS_NUMBER={nhs_number}")

    # Write .env file
    with open('.env', 'w') as f:
        f.write('\n'.join(env_content) + '\n')
    print("\n✅ Created .env file successfully!")

    # Create .gitignore if it doesn't exist
    gitignore_path = '.gitignore'
    has_env = False
    if os.path.exists(gitignore_path):
        with open(gitignore_path, 'r') as f:
            if '.env' in f.read():
                has_env = True

    if not has_env:
        with open(gitignore_path, 'a') as f:
            f.write('\n.env\n')
        print("✅ Added .env to .gitignore")


def setup_1password_config(env_content):
    # Check if 1Password CLI is installed
    try:
        res = subprocess.run(['op', '--version'], capture_output=True, text=True, check=True)
    except (subprocess.CalledProcessError, FileNotFoundError):
        print("\n❌ 1Password CLI not found!")
        print("Please install it first: brew install --cask 1password-cli")
        sys.exit(1)

    # Check for multiple accounts
    accounts = []
    try:
        res = subprocess.run(['op', 'account', 'list'], capture_output=True, text=True)
        if res.returncode == 0:
            lines = res.stdout.strip().splitlines()
            if len(lines) > 1:
                # First line is header, drop it
                for line in lines[1:]:
                    parts = re.split(r'\s{2,}', line.strip())
                    if len(parts) >= 2:
                        accounts.append({'url': parts[0], 'email': parts[1]})
    except Exception as e:
        pass

    selected_account = None
    if len(accounts) > 1:
        print("\nMultiple 1Password accounts found:")
        for idx, acc in enumerate(accounts):
            print(f"{idx + 1}. {acc['email']} ({acc['url']})")

        while True:
            try:
                choice_str = input(f"\nSelect account number (1-{len(accounts)}): ").strip()
                choice = int(choice_str)
                if 1 <= choice <= len(accounts):
                    selected_account = accounts[choice - 1]
                    break
            except (ValueError, KeyboardInterrupt, EOFError):
                pass
            print("Invalid choice. Please try again.")

        env_content.append("# 1Password Account")
        env_content.append(f"ONEPASSWORD_ACCOUNT={selected_account['url']}")
        print(f"\n✅ Selected account: {selected_account['email']}")
    elif len(accounts) == 1:
        selected_account = accounts[0]
        env_content.append("# 1Password Account")
        env_content.append(f"ONEPASSWORD_ACCOUNT={selected_account['url']}")
        print(f"\n✅ Automatically using account: {selected_account['email']}")

    # Check if signed in
    account_flag_list = []
    if selected_account:
        account_flag_list = ["--account", selected_account['url']]

    whoami_cmd = ["op", "whoami"] + account_flag_list
    res = subprocess.run(whoami_cmd, capture_output=True, text=True)
    if res.returncode != 0:
        flag_str = f" --account {selected_account['url']}" if selected_account else ""
        print("\n⚠️  You need to sign in to 1Password CLI first")
        print(f"Run: eval $(op signin{flag_str})")
        sys.exit(1)

    item_name = input("\nEnter the name of your NHS login item in 1Password (e.g., 'NHS'): ").strip()

    # Verify the item exists and get its details
    get_item_cmd = ["op", "item", "get", item_name, "--format=json"] + account_flag_list
    res = subprocess.run(get_item_cmd, capture_output=True, text=True)

    if res.returncode == 0:
        try:
            item = json.loads(res.stdout)
            print(f"\n✅ Found 1Password item: {item.get('title')}")
            print(f"   ID: {item.get('id')}")

            email_field = None
            password_field = None

            for field in item.get('fields', []):
                val = field.get('value', '')
                label = field.get('label', '') or ''
                ftype = field.get('type', '') or ''

                if val and '@' in val:
                    email_field = field
                elif ftype == 'CONCEALED' or label.lower() == 'password':
                    password_field = field

            if email_field:
                print(f"   Email: {email_field.get('value')}")
            else:
                print("   ⚠️  Warning: Could not find email field")

            if password_field:
                print("   Password: [hidden]")
            else:
                print("   ⚠️  Warning: Could not find password field")

            env_content.append("# 1Password Configuration")
            env_content.append(f"# Using UUID for reliability (item name: {item.get('title')})")
            env_content.append(f"ONEPASSWORD_NHS_ITEM={item.get('id')}")
            if selected_account and not any(line.startswith("ONEPASSWORD_ACCOUNT") for line in env_content):
                env_content.append(f"ONEPASSWORD_ACCOUNT={selected_account['url']}")
        except Exception as e:
            print(f"\n❌ Failed to parse 1Password item output: {e}")
            sys.exit(1)
    else:
        print(f"\n❌ Could not find 1Password item '{item_name}'")
        print(f"Error: {res.stderr}")
        sys.exit(1)


def setup_manual_config(env_content):
    email = input("\nEnter your NHS email address: ").strip()
    password = getpass.getpass("Enter your NHS password: ")

    env_content.append("# NHS Login Credentials")
    env_content.append(f"NHS_EMAIL={email}")
    env_content.append(f"NHS_PASSWORD={password}")


if __name__ == "__main__":
    setup_env_file()
