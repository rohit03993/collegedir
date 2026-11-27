-- New catalogue only. Never run this against admission_setu or admission_setu1.

CREATE TABLE IF NOT EXISTS states_cities (
    state text NOT NULL,
    city text NOT NULL,
    PRIMARY KEY (state, city)
);

CREATE TABLE IF NOT EXISTS courses (
    slug text PRIMARY KEY,
    name text NOT NULL,
    category text,
    level text,
    duration text,
    description text
);

CREATE TABLE IF NOT EXISTS colleges (
    slug text PRIMARY KEY,
    name text NOT NULL,
    city text,
    state text,
    ownership text,
    category text,
    rating numeric,
    reviews integer,
    fees_text text,
    image_source text,
    logo_source text,
    approvals text[] NOT NULL DEFAULT '{}',
    established integer,
    description text,
    admission text,
    cutoff text,
    placement text,
    facilities text,
    hostel text,
    gallery text[] NOT NULL DEFAULT '{}',
    tags text[] NOT NULL DEFAULT '{}',
    priority integer NOT NULL DEFAULT 50
);

CREATE TABLE IF NOT EXISTS course_fees (
    id bigserial PRIMARY KEY,
    college_slug text NOT NULL,
    course_name text,
    course_group text,
    specialization text,
    fee_amount numeric,
    fee_type text,
    year text
);

CREATE INDEX IF NOT EXISTS course_fees_college_idx ON course_fees (college_slug);
CREATE INDEX IF NOT EXISTS course_fees_group_idx ON course_fees (course_group);
CREATE INDEX IF NOT EXISTS colleges_state_idx ON colleges (state);
CREATE INDEX IF NOT EXISTS colleges_city_idx ON colleges (city);
CREATE INDEX IF NOT EXISTS colleges_category_idx ON colleges (category);

CREATE TABLE IF NOT EXISTS exams (
    slug text PRIMARY KEY,
    name text NOT NULL,
    category text,
    exam_date text,
    description text,
    summary text,
    is_top boolean NOT NULL DEFAULT false
);

CREATE TABLE IF NOT EXISTS articles (
    slug text PRIMARY KEY,
    title text NOT NULL,
    description text,
    category text
);

CREATE TABLE IF NOT EXISTS scholarships (
    slug text PRIMARY KEY,
    title text NOT NULL,
    provider text,
    amount text,
    deadline text,
    description text
);

CREATE TABLE IF NOT EXISTS faqs (
    id bigserial PRIMARY KEY,
    page text,
    item_slug text,
    question text NOT NULL,
    answer text NOT NULL,
    display_order integer NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS faqs_item_idx ON faqs (page, item_slug);
