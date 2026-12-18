CREATE TYPE "public"."account_kind" AS ENUM('live', 'eval', 'funded', 'sim');--> statement-breakpoint
CREATE TYPE "public"."drawdown_type" AS ENUM('eod', 'intraday_trailing', 'static');--> statement-breakpoint
CREATE TYPE "public"."job_status" AS ENUM('queued', 'running', 'done', 'failed');--> statement-breakpoint
CREATE TYPE "public"."platform" AS ENUM('tradovate', 'ninjatrader', 'rithmic', 'other');--> statement-breakpoint
CREATE TYPE "public"."report_kind" AS ENUM('initial', 'cycle');--> statement-breakpoint
CREATE TYPE "public"."report_status" AS ENUM('pending', 'ready', 'held', 'failed');--> statement-breakpoint
CREATE TYPE "public"."trader_level" AS ENUM('new', 'experienced');--> statement-breakpoint
CREATE TYPE "public"."upload_status" AS ENUM('pending', 'parsed', 'failed');--> statement-breakpoint
CREATE TABLE "accounts" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"trader_id" uuid NOT NULL,
	"external_name" text NOT NULL,
	"kind" "account_kind" NOT NULL,
	"commission_per_side" numeric(10, 4) NOT NULL,
	"drawdown_limit" numeric(12, 2),
	"drawdown_type" "drawdown_type",
	CONSTRAINT "accounts_trader_external_name_key" UNIQUE("trader_id","external_name"),
	CONSTRAINT "accounts_id_trader_key" UNIQUE("id","trader_id"),
	CONSTRAINT "accounts_commission_nonnegative" CHECK ("accounts"."commission_per_side" >= 0),
	CONSTRAINT "accounts_drawdown_limit_positive" CHECK ("accounts"."drawdown_limit" IS NULL OR "accounts"."drawdown_limit" > 0),
	CONSTRAINT "accounts_drawdown_pair" CHECK (("accounts"."drawdown_limit" IS NULL) = ("accounts"."drawdown_type" IS NULL))
);
--> statement-breakpoint
CREATE TABLE "column_maps" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"trader_id" uuid NOT NULL,
	"name" text NOT NULL,
	"map" jsonb NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	CONSTRAINT "column_maps_trader_name_key" UNIQUE("trader_id","name")
);
--> statement-breakpoint
CREATE TABLE "fills" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"trader_id" uuid NOT NULL,
	"upload_id" uuid NOT NULL,
	"account_id" uuid NOT NULL,
	"payload_enc" "bytea" NOT NULL,
	"fingerprint" text NOT NULL,
	"fill_id" text,
	CONSTRAINT "fills_fingerprint_hmac_hex" CHECK ("fills"."fingerprint" ~ '^[0-9a-f]{64}$')
);
--> statement-breakpoint
CREATE TABLE "jobs" (
	"id" bigint PRIMARY KEY GENERATED ALWAYS AS IDENTITY (sequence name "jobs_id_seq" INCREMENT BY 1 MINVALUE 1 MAXVALUE 9223372036854775807 START WITH 1 CACHE 1),
	"trader_id" uuid NOT NULL,
	"kind" text NOT NULL,
	"payload" jsonb DEFAULT '{}'::jsonb NOT NULL,
	"status" "job_status" DEFAULT 'queued' NOT NULL,
	"attempts" integer DEFAULT 0 NOT NULL,
	"locked_at" timestamp with time zone,
	"error" text,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	CONSTRAINT "jobs_locked_iff_running" CHECK (("jobs"."status" = 'running') = ("jobs"."locked_at" IS NOT NULL))
);
--> statement-breakpoint
CREATE TABLE "plans" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"trader_id" uuid NOT NULL,
	"cycle_no" integer NOT NULL,
	"rules" jsonb NOT NULL,
	"targets" jsonb NOT NULL,
	"adopted_at" timestamp with time zone,
	CONSTRAINT "plans_trader_cycle_key" UNIQUE("trader_id","cycle_no")
);
--> statement-breakpoint
CREATE TABLE "reports" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"trader_id" uuid NOT NULL,
	"kind" "report_kind" NOT NULL,
	"engine_result_enc" "bytea",
	"report_enc" "bytea",
	"status" "report_status" DEFAULT 'pending' NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL
);
--> statement-breakpoint
CREATE TABLE "share_links" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"report_id" uuid NOT NULL,
	"token_hash" "bytea" NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"revoked_at" timestamp with time zone,
	CONSTRAINT "share_links_token_hash_unique" UNIQUE("token_hash"),
	CONSTRAINT "share_links_token_hash_sha256" CHECK (octet_length("share_links"."token_hash") = 32)
);
--> statement-breakpoint
CREATE TABLE "traders" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"clerk_user_id" text NOT NULL,
	"tz" text DEFAULT 'America/New_York' NOT NULL,
	"platform" "platform",
	"default_commission_per_side" numeric(10, 4),
	"stated_stop_pts" numeric(10, 2),
	"level" "trader_level",
	CONSTRAINT "traders_clerk_user_id_unique" UNIQUE("clerk_user_id"),
	CONSTRAINT "traders_default_commission_nonnegative" CHECK ("traders"."default_commission_per_side" IS NULL OR "traders"."default_commission_per_side" >= 0),
	CONSTRAINT "traders_stated_stop_positive" CHECK ("traders"."stated_stop_pts" IS NULL OR "traders"."stated_stop_pts" > 0)
);
--> statement-breakpoint
CREATE TABLE "uploads" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"trader_id" uuid NOT NULL,
	"platform" text NOT NULL,
	"source_tz" text NOT NULL,
	"status" "upload_status" DEFAULT 'pending' NOT NULL,
	"warnings" jsonb DEFAULT '[]'::jsonb NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	CONSTRAINT "uploads_id_trader_key" UNIQUE("id","trader_id")
);
--> statement-breakpoint
ALTER TABLE "accounts" ADD CONSTRAINT "accounts_trader_id_traders_id_fk" FOREIGN KEY ("trader_id") REFERENCES "public"."traders"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "column_maps" ADD CONSTRAINT "column_maps_trader_id_traders_id_fk" FOREIGN KEY ("trader_id") REFERENCES "public"."traders"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "fills" ADD CONSTRAINT "fills_trader_id_traders_id_fk" FOREIGN KEY ("trader_id") REFERENCES "public"."traders"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "fills" ADD CONSTRAINT "fills_upload_trader_fk" FOREIGN KEY ("upload_id","trader_id") REFERENCES "public"."uploads"("id","trader_id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "fills" ADD CONSTRAINT "fills_account_trader_fk" FOREIGN KEY ("account_id","trader_id") REFERENCES "public"."accounts"("id","trader_id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "jobs" ADD CONSTRAINT "jobs_trader_id_traders_id_fk" FOREIGN KEY ("trader_id") REFERENCES "public"."traders"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "plans" ADD CONSTRAINT "plans_trader_id_traders_id_fk" FOREIGN KEY ("trader_id") REFERENCES "public"."traders"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "reports" ADD CONSTRAINT "reports_trader_id_traders_id_fk" FOREIGN KEY ("trader_id") REFERENCES "public"."traders"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "share_links" ADD CONSTRAINT "share_links_report_id_reports_id_fk" FOREIGN KEY ("report_id") REFERENCES "public"."reports"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "uploads" ADD CONSTRAINT "uploads_trader_id_traders_id_fk" FOREIGN KEY ("trader_id") REFERENCES "public"."traders"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
CREATE INDEX "fills_account_fingerprint_idx" ON "fills" USING btree ("account_id","fingerprint");--> statement-breakpoint
CREATE INDEX "fills_upload_idx" ON "fills" USING btree ("upload_id");--> statement-breakpoint
CREATE INDEX "fills_trader_idx" ON "fills" USING btree ("trader_id");--> statement-breakpoint
CREATE INDEX "jobs_queued_idx" ON "jobs" USING btree ("id") WHERE "jobs"."status" = 'queued';--> statement-breakpoint
CREATE INDEX "jobs_running_locked_idx" ON "jobs" USING btree ("locked_at") WHERE "jobs"."status" = 'running';--> statement-breakpoint
CREATE INDEX "jobs_trader_idx" ON "jobs" USING btree ("trader_id");--> statement-breakpoint
CREATE INDEX "reports_trader_idx" ON "reports" USING btree ("trader_id");--> statement-breakpoint
CREATE INDEX "share_links_report_idx" ON "share_links" USING btree ("report_id");--> statement-breakpoint
CREATE INDEX "uploads_trader_idx" ON "uploads" USING btree ("trader_id");