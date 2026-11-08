SELECT name, department, salary
FROM employees e1
WHERE EXISTS (
    SELECT 1 
    FROM employees e2 
    WHERE e2.manager_id = e1.id
)
ORDER BY department, name
