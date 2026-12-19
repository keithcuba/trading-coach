CREATE TYPE "public"."plan_status" AS ENUM('free', 'active', 'past_due', 'canceled');--> statement-breakpoint
CREATE TABLE "stripe_events" (
	"id" text PRIMARY KEY NOT NULL,
	"type" text NOT NULL,
	"processed_at" timestamp with time zone DEFAULT now() NOT NULL
);
--> statement-breakpoint
ALTER TABLE "traders" ADD COLUMN "plan_status" "plan_status" DEFAULT 'free' NOT NULL;--> statement-breakpoint
ALTER TABLE "traders" ADD COLUMN "stripe_customer_id" text;--> statement-breakpoint
ALTER TABLE "traders" ADD COLUMN "stripe_subscription_id" text;--> statement-breakpoint
ALTER TABLE "traders" ADD COLUMN "plan_updated_at" timestamp with time zone;--> statement-breakpoint
ALTER TABLE "traders" ADD COLUMN "plan_past_due_at" timestamp with time zone;--> statement-breakpoint
ALTER TABLE "traders" ADD COLUMN "stripe_checkout_session_id" text;--> statement-breakpoint
ALTER TABLE "traders" ADD CONSTRAINT "traders_stripe_customer_id_unique" UNIQUE("stripe_customer_id");