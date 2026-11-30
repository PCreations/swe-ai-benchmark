# PR #6439: Add weekday-based bookable hours (#6439)
Merged 2024-08-20; Python app lines changed: 188; app lines: 258

## PR description
This came up for Labotel, but it's useful in general, e.g. for rooms that can only be booked during a week (or a weekend).

## Screening notes
Need: Room admins want to restrict a room's bookable hours per weekday (e.g. weekdays only), and booking/availability must respect it.
Interface a test would need: ['BookableHours.weekday', 'room admin API bookable_hours payload', 'Room.check_bookable_hours']
