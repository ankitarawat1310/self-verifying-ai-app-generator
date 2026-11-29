INSERT INTO tasks (title, description, priority, completed, created_at) VALUES
('Write project plan', 'Draft the initial scope and milestones.', 2, FALSE, '2024-01-31 09:30:00'),
('Review pull requests', 'Check open changes and leave feedback.', 3, TRUE, '2024-01-31 10:00:00'),
('Prepare release notes', NULL, 1, FALSE, '2024-01-31 10:30:00')
ON CONFLICT DO NOTHING;
