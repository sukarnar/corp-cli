# llmc

A command-line client for local and self-hosted LLMs, for networks that use a private CA or client certificates.

It works with servers that offer the OpenAI-compatible API, such as Ollama, vLLM, LM Studio and llama.cpp. The core has no third-party dependencies.

## Install

Needs Python 3.11 or later. From this folder:

```
pip install .
pip install ".[pfx]"    # also read .pfx / .p12 client certificates
```

## Use

```
llmc doctor                                   # check config, certificates, connection
llmc models
llmc ask "Explain mutual TLS in two sentences"
llmc ask "Review this" -f app.py
git diff | llmc ask "Write a commit message"
llmc chat
```

With no configuration it talks to Ollama at `http://127.0.0.1:11434/v1`. If the server has one model, it is used; otherwise pass `-m`.

## Certificates

```
llmc doctor --base-url https://llm.corp.example/v1 --ca corp-root.pem --cert me.pem --key me.key
```

| Setting (`[tls]`) | Flag | Meaning |
|---|---|---|
| `ca_bundle` | `--ca` | Extra CA to trust (PEM or DER) |
| `ca_only` | `--ca-only` | Trust only that CA, not the system store |
| `client_cert` | `--cert` | Client certificate: PEM, or `.pfx`/`.p12` |
| `client_key` | `--key` | Private key, if it is not in the PEM certificate file |
| `strict_x509` | | Also enforce strict RFC 5280 checks, which many internal CAs fail |

- On Windows, CAs in the Windows certificate store (for example, deployed by Group Policy) are trusted already. On macOS, Python may not read the keychain, so set `ca_bundle`.
- Encrypted keys: set `LLMC_KEY_PASSWORD`, or type the password when asked.
- Client certificates must be files. Keys held only in the Windows certificate store, a smart card or a TPM are not supported.
- Revocation (CRL/OCSP) is not checked.

## Configure

`llmc config init` creates a commented file at `~/.llmc/config.toml`. `llmc config show` prints the result of all layers:

managed file < user file < profile < environment < flags

Environment variables: `LLMC_BASE_URL`, `LLMC_MODEL`, `LLMC_API_KEY`, `LLMC_CA_BUNDLE`, `LLMC_CLIENT_CERT`, `LLMC_CLIENT_KEY`, `LLMC_KEY_PASSWORD`, `LLMC_PROFILE`, `LLMC_CONFIG`.

### For IT

Deploy defaults for everyone in `C:\ProgramData\llmc\config.toml` (Windows) or `/etc/llmc/config.toml`:

```toml
base_url = "https://llm.corp.example/v1"

[tls]
ca_bundle = 'C:\ProgramData\llmc\corp-root.pem'

[policy]
allowed_hosts = ["llm.corp.example", "127.0.0.1"]
```

Make that folder writable by administrators only; Windows does not do this by default. `allowed_hosts` prevents mistakes, but a determined user can bypass any client-side check, so enforce access on the network too.

## Security behaviour

- Certificate and host name checks cannot be turned off. The minimum is TLS 1.2.
- Plain `http://` is refused except to this computer, unless `allow_plain_http = true`.
- Redirects and proxy variables are ignored: prompts go only to the configured host.
- API keys are read from the environment only. Prompts and replies are not saved or logged by llmc.
- A `.pfx` key is briefly written to a temporary file, encrypted with a random one-time passphrase, because Python can only load keys from files.

## Exit codes

0 success, 1 other error, 2 usage or configuration, 3 TLS, 4 connection, 5 authentication, 130 interrupted.

## Test

```
pip install -e ".[dev]"
pytest
```
