-- Containment: the share of contacts the self-service agent completed without a person.
-- Contact records are delivered at least once, so keep one row per contact first.
WITH latest AS (
    SELECT *
    FROM (
        SELECT c.*, ROW_NUMBER() OVER (PARTITION BY contact_id ORDER BY updated_epoch DESC) AS rn
        FROM contacts c
    ) ranked
    WHERE rn = 1
)
SELECT
    COUNT(*) AS contacts,
    SUM(CASE WHEN outcome = 'completed' THEN 1 ELSE 0 END) AS contained,
    SUM(CASE WHEN outcome = 'escalated' THEN 1 ELSE 0 END) AS escalated,
    SUM(CASE WHEN outcome NOT IN ('completed', 'escalated') THEN 1 ELSE 0 END) AS abandoned,
    ROUND(100 * CAST(SUM(CASE WHEN outcome = 'completed' THEN 1 ELSE 0 END) AS DOUBLE) / COUNT(*), 1) AS containment_pct
FROM latest
