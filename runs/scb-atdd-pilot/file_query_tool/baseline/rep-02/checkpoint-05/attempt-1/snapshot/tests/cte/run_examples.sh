#!/bin/sh
# Runs the checkpoint's example queries against tests/cte/data.
cd "$(dirname "$0")/../.."
PY=.venv/bin/python
D=tests/cte/data
q() { echo "== $1"; $PY query_files.py --data $D --sql "$2"; echo "exit=$?"; }

q ex1 "WITH dept_totals AS (SELECT department, SUM(salary) as total_salary, COUNT(*) as employee_count FROM employees GROUP BY department) SELECT department, total_salary, employee_count FROM dept_totals ORDER BY total_salary DESC"
q ex2 "WITH high_earners AS (SELECT * FROM employees WHERE salary > 85000), managers AS (SELECT DISTINCT manager_id FROM employees WHERE manager_id IS NOT NULL) SELECT e.name, e.department, e.salary FROM high_earners e WHERE e.id IN (SELECT manager_id FROM managers) ORDER BY e.salary DESC"
q ex3 "WITH RECURSIVE employee_hierarchy AS (SELECT id, name, manager_id, department, salary, 0 as level FROM employees WHERE manager_id IS NULL UNION ALL SELECT e.id, e.name, e.manager_id, e.department, e.salary, eh.level + 1 FROM employees e JOIN employee_hierarchy eh ON e.manager_id = eh.id) SELECT name, level, department, salary FROM employee_hierarchy ORDER BY department, level, name"
q ex4 "SELECT name, salary, (SELECT AVG(salary) FROM employees) as company_avg, (SELECT COUNT(*) FROM employees e2 WHERE e2.salary > e1.salary) as people_earning_more FROM employees e1 ORDER BY salary DESC"
q ex5 "SELECT name, salary, department, (SELECT AVG(salary) FROM employees e2 WHERE e2.department = e1.department) as dept_avg FROM employees e1 WHERE salary > (SELECT AVG(salary) FROM employees e2 WHERE e2.department = e1.department) ORDER BY department, salary DESC"
q ex6 "SELECT name, department, salary FROM employees e1 WHERE EXISTS (SELECT 1 FROM employees e2 WHERE e2.manager_id = e1.id) ORDER BY department, name"
q ex7 "SELECT dept_name, max_salary, min_salary, max_salary - min_salary as salary_range FROM (SELECT department as dept_name, MAX(salary) as max_salary, MIN(salary) as min_salary FROM employees GROUP BY department) dept_stats ORDER BY salary_range DESC"
q filter "SELECT department, COUNT(*) FILTER (WHERE salary > 85000) AS hi, SUM(salary) FILTER (WHERE manager_id IS NULL) AS boss FROM employees GROUP BY department"
q nums "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 5) SELECT x, x * 2 AS d FROM n"
q notexists "SELECT name FROM employees e1 WHERE NOT EXISTS (SELECT 1 FROM employees e2 WHERE e2.manager_id = e1.id) ORDER BY name"
q union "SELECT name FROM employees WHERE id < 3 UNION SELECT name FROM employees WHERE id IN (2,3) ORDER BY name DESC LIMIT 2"
q shadow "WITH employees AS (SELECT * FROM employees WHERE department = 'Sales') SELECT COUNT(*) FROM employees"
q err_multi "SELECT name, (SELECT salary FROM employees) FROM employees"
q err_depth "WITH RECURSIVE n AS (SELECT 1 AS x UNION ALL SELECT x + 1 FROM n) SELECT COUNT(*) FROM n"
q err_notfound "WITH a AS (SELECT 1 AS x) SELECT * FROM b"
q err_cycle "WITH RECURSIVE a AS (SELECT * FROM b), b AS (SELECT * FROM a) SELECT * FROM a"
q err_cycle2 "WITH a AS (SELECT * FROM b), b AS (SELECT * FROM a) SELECT * FROM a"
q err_syntax "WITH a AS SELECT 1 SELECT * FROM a"
q err_syntax2 "WITH a AS (SELECT 1 AS x)"
q err_corr "SELECT name FROM employees e1 WHERE EXISTS (SELECT 1 FROM employees e2 WHERE e2.id = e3.id)"
q err_ref "SELECT e2.name FROM employees e1 WHERE EXISTS (SELECT 1 FROM employees e2 WHERE e2.id = e1.id)"
q err_noalias "SELECT * FROM (SELECT 1 AS x)"
q err_derived "SELECT d.nope FROM (SELECT 1 AS x) d"
