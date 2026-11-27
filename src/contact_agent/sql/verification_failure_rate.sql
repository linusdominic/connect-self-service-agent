-- Of the contacts that attempted identity verification, how many did not get through.
WITH latest AS (
    SELECT *
    FROM (
        SELECT c.*, ROW_NUMBER() OVER (PARTITION BY contact_id ORDER BY updated_epoch DESC) AS rn
        FROM contacts c
    ) ranked
    WHERE rn = 1
)
SELECT
    COUNT(*) AS contacts_attempting,
    SUM(CASE WHEN verification_outcome = 'verified' THEN 1 ELSE 0 END) AS verified,
    SUM(CASE WHEN verification_outcome <> 'verified' THEN 1 ELSE 0 END) AS failed,
    SUM(CASE WHEN verification_outcome = 'locked' THEN 1 ELSE 0 END) AS locked_out,
    ROUND(100 * CAST(SUM(CASE WHEN verification_outcome <> 'verified' THEN 1 ELSE 0 END) AS DOUBLE) / COUNT(*), 1) AS failure_pct
FROM latest
WHERE verification_outcome <> 'not_attempted'
