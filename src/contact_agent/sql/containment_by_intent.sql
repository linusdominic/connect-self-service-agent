-- Containment by what the customer wanted.
WITH latest AS (
    SELECT *
    FROM (
        SELECT c.*, ROW_NUMBER() OVER (PARTITION BY contact_id ORDER BY updated_epoch DESC) AS rn
        FROM contacts c
    ) ranked
    WHERE rn = 1
)
SELECT
    intent,
    COUNT(*) AS contacts,
    SUM(CASE WHEN outcome = 'completed' THEN 1 ELSE 0 END) AS contained,
    SUM(CASE WHEN outcome = 'escalated' THEN 1 ELSE 0 END) AS escalated,
    ROUND(100 * CAST(SUM(CASE WHEN outcome = 'completed' THEN 1 ELSE 0 END) AS DOUBLE) / COUNT(*), 1) AS containment_pct
FROM latest
GROUP BY intent
ORDER BY contacts DESC, intent
