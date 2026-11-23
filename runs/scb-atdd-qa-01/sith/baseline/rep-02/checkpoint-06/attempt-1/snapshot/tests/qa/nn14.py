class Node:
    def __init__(self, val, next=None):
        self.val = val
        self.next = next

head = Node(1, Node(2))
cur = head
while cur is not None:
    cur
    cur = cur.next

def walk(n):
    while n is not None:
        n.val
        n = n.next

walk(head)
x = None
for i in range(3):
    if x is not None:
        x
    x = i
