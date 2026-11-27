-- Why contacts went to a person.
WITH latest AS (
    SELECT *
    FROM (
        SELECT c.*, ROW_NUMBER() OVER (PARTITION BY contact_id ORDER BY updated_epoch DESC) AS rn
        FROM contacts c
    ) ranked
    WHERE rn = 1
)
SELECT
    escalation_reason,
    COUNT(*) AS contacts,
    SUM(CASE WHEN verified THEN 1 ELSE 0 END) AS verified_at_handoff
FROM latest
WHERE outcome = 'escalated'
GROUP BY escalation_reason
ORDER BY contacts DESC, escalation_reason
