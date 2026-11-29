INSERT INTO customers (first_name, last_name, email, phone, address) 
VALUES 
('John', 'Doe', 'john.doe@example.com', '555-1234', '123 Main St') ON CONFLICT DO NOTHING,
('Jane', 'Smith', 'jane.smith@example.com', '555-5678', '456 Oak Ave') ON CONFLICT DO NOTHING,
('Bob', 'Johnson', 'bob.johnson@example.com', '555-9012', '789 Pine Rd') ON CONFLICT DO NOTHING;
