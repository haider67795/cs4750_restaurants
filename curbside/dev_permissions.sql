-- Developer-level database security for the Curbside project.
--
-- Run once as root (the Cloud SQL administrator). Root is used only for
-- administration: running scripts like this one and changing the schema or
-- triggers. All other development work uses the shared developer account below.
-- The end-user app account (curbside_app) is configured in app_permissions.sql.
--
-- The team shares one developer account, curbside_developer, through the
-- curbside_dev role. It can read and change rows in every table, but it cannot:
--   - create, alter, or drop tables, triggers, or other database objects
--   - create users or grant privileges (no GRANT OPTION)
--   - read or set password hashes, or create or delete user accounts
--   - delete customer reviews (removed by the REVOKE in section 3)
--   - access any database other than restaurants

-- ---------------------------------------------------------------------------
-- 1. Developer role
-- ---------------------------------------------------------------------------
CREATE ROLE IF NOT EXISTS curbside_dev;

-- Full row access, granted table by table so the User table can be limited to
-- individual columns.
GRANT SELECT, INSERT, UPDATE, DELETE ON restaurants.Cuisine        TO curbside_dev;
GRANT SELECT, INSERT, UPDATE, DELETE ON restaurants.Location       TO curbside_dev;
GRANT SELECT, INSERT, UPDATE, DELETE ON restaurants.Vendor         TO curbside_dev;
GRANT SELECT, INSERT, UPDATE, DELETE ON restaurants.VendorBase     TO curbside_dev;
GRANT SELECT, INSERT, UPDATE, DELETE ON restaurants.VendorCuisine  TO curbside_dev;
GRANT SELECT, INSERT, UPDATE, DELETE ON restaurants.OperatingStop  TO curbside_dev;
GRANT SELECT, INSERT, UPDATE, DELETE ON restaurants.OperatingHours TO curbside_dev;
GRANT SELECT, INSERT, UPDATE, DELETE ON restaurants.MenuItem       TO curbside_dev;
GRANT SELECT, INSERT, UPDATE, DELETE ON restaurants.MenuItemPhoto  TO curbside_dev;
GRANT SELECT, INSERT, UPDATE, DELETE ON restaurants.Review         TO curbside_dev;
GRANT SELECT, INSERT, UPDATE, DELETE ON restaurants.Photo          TO curbside_dev;
GRANT SELECT, INSERT, UPDATE, DELETE ON restaurants.ReviewPhoto    TO curbside_dev;
GRANT SELECT, INSERT, UPDATE, DELETE ON restaurants.FoodPermit     TO curbside_dev;
GRANT SELECT, INSERT, UPDATE, DELETE ON restaurants.Manages        TO curbside_dev;
GRANT SELECT, INSERT, UPDATE, DELETE ON restaurants.Favorites      TO curbside_dev;
-- Accounts are created through the app, which hashes passwords. Developers can
-- view and correct profile fields but never read or set password_hash, and
-- cannot create or delete accounts.
GRANT SELECT (user_id, display_name, email, joined_at),
      UPDATE (display_name, email)
    ON restaurants.`User` TO curbside_dev;

-- ---------------------------------------------------------------------------
-- 2. Shared developer account
-- ---------------------------------------------------------------------------
-- RANDOM PASSWORD makes MySQL print a generated password in the result grid.
-- Copy it right away and share it with teammates privately; MySQL does not
-- show it again.
CREATE USER IF NOT EXISTS 'curbside_developer'@'%' IDENTIFIED BY RANDOM PASSWORD;
GRANT curbside_dev TO 'curbside_developer'@'%';
SET DEFAULT ROLE curbside_dev TO 'curbside_developer'@'%';

-- ---------------------------------------------------------------------------
-- 3. Example REVOKE: tighten the role after the fact
-- ---------------------------------------------------------------------------
-- Reviews belong to the customers who wrote them. Developers may fix them, but
-- removing a review should go through the app so its photos are cleaned up too.
REVOKE DELETE ON restaurants.Review FROM curbside_dev;

-- ---------------------------------------------------------------------------
-- 4. Verify
-- ---------------------------------------------------------------------------
SHOW GRANTS FOR curbside_dev;
SHOW GRANTS FOR 'curbside_developer'@'%' USING curbside_dev;
