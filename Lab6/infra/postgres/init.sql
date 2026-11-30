-- Database per service: кожен мікросервіс має власну БД і не бачить даних інших.
-- Кодування задано явно: у JSONB зберігаються українські назви категорій.
CREATE DATABASE users_db        ENCODING 'UTF8' TEMPLATE template0;
CREATE DATABASE catalog_db      ENCODING 'UTF8' TEMPLATE template0;
CREATE DATABASE workout_db      ENCODING 'UTF8' TEMPLATE template0;
CREATE DATABASE planning_db     ENCODING 'UTF8' TEMPLATE template0;
CREATE DATABASE analytics_db    ENCODING 'UTF8' TEMPLATE template0;
CREATE DATABASE notification_db ENCODING 'UTF8' TEMPLATE template0;
