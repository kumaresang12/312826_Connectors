// Local Vault — file storage so secrets survive a restart.
//
// Dev mode (`vault server -dev`) is in-memory only. That made every
// `docker compose up` wipe the KV store while the connections in
// Postgres kept pointing at `vault://` refs, so runs failed with
// `InvalidPath` until someone remembered to re-seed. File storage plus
// a named volume removes the failure mode: credentials entered once in
// the console wizard stay valid across restarts.
//
// NOT a production posture. The unseal key and root token are written
// to the data volume by bootstrap.sh so the container can unseal itself
// unattended — fine for a laptop, unacceptable anywhere real, where you
// would use auto-unseal backed by a KMS/HSM.

storage "file" {
  path = "/vault/file"
}

listener "tcp" {
  address     = "0.0.0.0:8200"
  tls_disable = 1
}

// Docker Desktop does not reliably grant the CAP_IPC_LOCK needed to
// mlock the process. Disabling it trades a hardening property we do not
// need locally for a container that starts every time.
disable_mlock = true

api_addr = "http://127.0.0.1:8200"
ui       = true
