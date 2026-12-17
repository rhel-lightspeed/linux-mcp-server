# SSH Configuration

The Linux MCP Server uses SSH to execute commands on remote Linux systems. This page covers how to set up and manage SSH connections.

## Setup

1. Verify passwordless SSH access to the target system: `ssh user@hostname "echo success"`.
1. Add host aliases to the `~/.ssh/config` file for easier access.
1. (Optional) Set the `LINUX_MCP_USER` environment variable if the remote user name is the same on all hosts and not using `~/.ssh/config`.

??? info "SSH Key Prerequisites"

    The MCP server requires **passwordless SSH authentication** (key-based, not password).

    **Check if you have SSH keys:**
    ```bash
    ls -la ~/.ssh/id_*
    ```

    **If no keys exist, generate them:**
    ```bash
    ssh-keygen -t ed25519 -C "your_email@example.com"
    ```

    **Copy your key to a remote host:**
    ```bash
    ssh-copy-id user@hostname
    ```

    **Test the connection:**
    ```bash
    ssh user@hostname "echo 'SSH working!'"
    ```

    If prompted for a password, key-based authentication is not configured correctly.

## Specifying Remote Hosts

Most MCP tools take a required `host` parameter. Pass `localhost` to run on the system the MCP server runs on; any other value is connected to over SSH and may be a fully qualified domain name (FQDN), an alias from `~/.ssh/config`, or an IP address.

A server can be configured to accept only one of the two - see [Host mode](config-reference.md#host-mode). `remote-only` is the default when the server runs in a container or on a platform other than Linux, where local execution would not tell the user anything useful. Under `local-only` there is no `host` parameter at all, since everything runs on the system the server runs on.

## Per-Host Configuration

If per-host connection settings are required, use `~/.ssh/config` and **do not** set `LINUX_MCP_USER`.

```
# ~/.ssh/config
Host webserver
  HostName 10.0.0.64
  User admin

Host dbserver
  HostName 10.0.0.128
  User postgres
  Port 2222
```

With this config, use `host="webserver"` in MCP tool calls instead of the full hostname.

!!! tip
    If `ssh-agent` is running, keys loaded into the session will be used automatically.

## Encrypted SSH Keys

!!! tip "Which method to use"
    It depends on how you run the server:

    - **Directly on your machine:** use [`ssh-agent`](#using-ssh-agent). The passphrase stays out of your MCP
      client's configuration and the server's environment, and the agent works with every key format whether or
      not the `bcrypt` extra is installed. Use [`LINUX_MCP_KEY_PASSPHRASE`](#using-linux_mcp_key_passphrase) only
      if you can't use an agent.
    - **In the container image:** mount the key and set
      [`LINUX_MCP_KEY_PASSPHRASE`](#using-linux_mcp_key_passphrase), as shown in the
      [client examples](clients.md). Forwarding the host's `ssh-agent` socket into the container can also work,
      but depends on the host's container runtime and security policy (such as SELinux) and is not covered here.

### Using ssh-agent

`ssh-agent` works with every key format, and no extra packages are needed. Unlock the key once and make sure `SSH_AUTH_SOCK` is set in the server's environment:

```bash
eval "$(ssh-agent -s)"     # if an agent is not already running
ssh-add ~/.ssh/id_ed25519  # prompts for the passphrase once
ssh-add -l                 # confirm the key is loaded
```

### Using LINUX_MCP_KEY_PASSPHRASE

Whether `LINUX_MCP_KEY_PASSPHRASE` (or `--key-passphrase`) can unlock a key depends on the key's format and on how the server was installed. Check the first line of the private key file:

```bash
head -1 ~/.ssh/id_ed25519
```

| First line | Format |
|------------|--------|
| `-----BEGIN OPENSSH PRIVATE KEY-----` | OpenSSH (the `ssh-keygen` default) |
| `-----BEGIN RSA PRIVATE KEY-----`, `-----BEGIN EC PRIVATE KEY-----`, `-----BEGIN ENCRYPTED PRIVATE KEY-----` | PEM |

| Installation | PEM key | OpenSSH key |
|--------------|---------|-------------|
| Container image | Yes | Yes |
| `linux-mcp-server[bcrypt]` | Yes | Yes |
| `linux-mcp-server` without the `bcrypt` extra (such as the Fedora RPM) | Yes | No - use `ssh-agent` |

Decrypting OpenSSH-format keys requires the `bcrypt` package. The container image includes it; for a Python installation, add the extra:

```bash
uv tool install 'linux-mcp-server[bcrypt]'
```

## Managing Host Keys

The Linux MCP Server enables SSH host key checking by default. Checking host keys guards against server spoofing and man-in-the-middle attacks but does require some additional setup and maintenance.

If a host is not yet in `known_hosts`, the connection will fail because there is no interactive prompt to accept the key.

If a host key changes, SSH connections will fail until the key is corrected in the `known_hosts` file.

### Adding Host Keys

To ensure the host's key is in the `known_hosts` file, connect to the host once:

```bash
ssh user@hostname
```

Accept the host key when prompted. This adds the key to `~/.ssh/known_hosts`, which is the default location the MCP server checks.

You can also add host keys without an interactive prompt using `ssh-keyscan`:

```bash
ssh-keyscan hostname >> ~/.ssh/known_hosts
```

!!! warning
    Using `ssh-keyscan` does not validate the authenticity of the host key. Only use this on trusted networks or verify the key fingerprint through an out-of-band channel.

### Using a Custom known_hosts File

By default, the server uses `~/.ssh/known_hosts`. To specify a different file:

```bash
linux-mcp-server --known-hosts-path /path/to/known_hosts
```

Or set the environment variable:

```bash
export LINUX_MCP_KNOWN_HOSTS_PATH=/path/to/known_hosts
```

### Disabling Host Key Checking

If you understand the implications and wish to disable host key checking, you can do so with a command line option:

```bash
linux-mcp-server --no-verify-host-keys
```

Or environment variable:

```bash
export LINUX_MCP_VERIFY_HOST_KEYS=false
```

!!! danger
    Disabling host key verification makes SSH connections vulnerable to man-in-the-middle attacks. Only disable this in trusted network environments such as isolated development or test networks.
