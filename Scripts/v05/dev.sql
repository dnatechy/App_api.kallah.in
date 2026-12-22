-- DEV only. Check DATABASE() before applying. Requires Admin v5 and sync v2.
CREATE TABLE IF NOT EXISTS org_v05_access (
	request_id VARCHAR(36) NOT NULL,
	mobile_mac VARCHAR(64) NOT NULL,
	suffix VARCHAR(4) NOT NULL,
	install VARCHAR(36) NOT NULL,
	proof_mac VARCHAR(64) NOT NULL,
	status VARCHAR(16) NOT NULL,
	code_hash VARCHAR(64),
	phone_id VARCHAR(36),
	attempts INTEGER NOT NULL,
	next_attempt BIGINT NOT NULL,
	created_at BIGINT NOT NULL,
	expires_at BIGINT NOT NULL,
	token_mac VARCHAR(64),
	device_id BIGINT,
	branch_id BIGINT,
	user_id BIGINT,
	PRIMARY KEY (request_id),
	UNIQUE (token_mac)
)ENGINE=InnoDB CHARSET=utf8mb4 COLLATE utf8mb4_bin;
CREATE INDEX IF NOT EXISTS ix_org_v05_access_mobile_mac ON org_v05_access (mobile_mac);
CREATE INDEX IF NOT EXISTS ix_org_v05_access_status ON org_v05_access (status);
