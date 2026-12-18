CREATE TYPE "public"."account_kind" AS ENUM('live', 'eval', 'sim');--> statement-breakpoint
CREATE TYPE "public"."drawdown_type" AS ENUM('eod', 'intraday_trailing');--> statement-breakpoint
CREATE TYPE "public"."report_kind" AS ENUM('initial', 'cycle');--> statement-breakpoint
CREATE TYPE "public"."trader_level" AS ENUM('new', 'experienced');--> statement-breakpoint
CREATE TABLE "accounts" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"trader_id" uuid NOT NULL,
	"external_name" text NOT NULL,
	"kind" "account_kind" NOT NULL,
	"commission_per_side" numeric(10, 4) NOT NULL,
	"drawdown_limit" numeric(12, 2),
	"drawdown_type" "drawdown_type",
	CONSTRAINT "accounts_trader_external_name_key" UNIQUE("trader_id","external_name"),
	CONSTRAINT "accounts_commission_nonnegative" CHECK ("accounts"."commission_per_side" >= 0),
	CONSTRAINT "accounts_drawdown_limit_positive" CHECK ("accounts"."drawdown_limit" IS NULL OR "accounts"."drawdown_limit" > 0),
	CONSTRAINT "accounts_drawdown_pair" CHECK (("accounts"."drawdown_limit" IS NULL) = ("accounts"."drawdown_type" IS NULL))
);
--> statement-breakpoint
CREATE TABLE "fills" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"upload_id" uuid NOT NULL,
	"account_id" uuid NOT NULL,
	"payload_enc" "bytea" NOT NULL,
	"fingerprint" text NOT NULL,
	"fill_id" text
);
--> statement-breakpoint
CREATE TABLE "jobs" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"kind" text NOT NULL,
	"payload" jsonb NOT NULL,
	"status" text DEFAULT 'queued' NOT NULL,
	"attempts" integer DEFAULT 0 NOT NULL,
	"error" text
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
	"report_json" jsonb,
	"status" text NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL
);
--> statement-breakpoint
CREATE TABLE "share_links" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"report_id" uuid NOT NULL,
	"token" text NOT NULL,
	"revoked_at" timestamp with time zone,
	CONSTRAINT "share_links_token_unique" UNIQUE("token")
);
--> statement-breakpoint
CREATE TABLE "traders" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"clerk_user_id" text NOT NULL,
	"tz" text DEFAULT 'America/New_York' NOT NULL,
	"stated_stop_pts" numeric(10, 2),
	"level" "trader_level" DEFAULT 'new' NOT NULL,
	CONSTRAINT "traders_clerk_user_id_unique" UNIQUE("clerk_user_id")
);
--> statement-breakpoint
CREATE TABLE "uploads" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"trader_id" uuid NOT NULL,
	"platform" text NOT NULL,
	"source_tz" text NOT NULL,
	"status" text NOT NULL,
	"warnings" jsonb DEFAULT '[]'::jsonb NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL
);
--> statement-breakpoint
ALTER TABLE "accounts" ADD CONSTRAINT "accounts_trader_id_traders_id_fk" FOREIGN KEY ("trader_id") REFERENCES "public"."traders"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "fills" ADD CONSTRAINT "fills_upload_id_uploads_id_fk" FOREIGN KEY ("upload_id") REFERENCES "public"."uploads"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "fills" ADD CONSTRAINT "fills_account_id_accounts_id_fk" FOREIGN KEY ("account_id") REFERENCES "public"."accounts"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "plans" ADD CONSTRAINT "plans_trader_id_traders_id_fk" FOREIGN KEY ("trader_id") REFERENCES "public"."traders"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "reports" ADD CONSTRAINT "reports_trader_id_traders_id_fk" FOREIGN KEY ("trader_id") REFERENCES "public"."traders"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "share_links" ADD CONSTRAINT "share_links_report_id_reports_id_fk" FOREIGN KEY ("report_id") REFERENCES "public"."reports"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "uploads" ADD CONSTRAINT "uploads_trader_id_traders_id_fk" FOREIGN KEY ("trader_id") REFERENCES "public"."traders"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
CREATE INDEX "fills_account_fingerprint_idx" ON "fills" USING btree ("account_id","fingerprint");