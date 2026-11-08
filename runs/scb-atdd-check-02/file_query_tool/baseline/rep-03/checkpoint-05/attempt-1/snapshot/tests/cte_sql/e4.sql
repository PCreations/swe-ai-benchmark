SELECT
    name,
    salary,
    (SELECT AVG(salary) FROM employees) as company_avg,
    (SELECT COUNT(*) FROM employees e2 WHERE e2.salary > e1.salary) as people_earning_more
FROM employees e1
ORDER BY salary DESC
