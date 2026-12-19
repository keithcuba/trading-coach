ALTER TABLE "plans" ADD COLUMN "progress_enc" "bytea";--> statement-breakpoint
ALTER TABLE "plans" ADD COLUMN "progress_at" timestamp with time zone;--> statement-breakpoint
ALTER TABLE "plans" ADD COLUMN "cycle_report_id" uuid;--> statement-breakpoint
ALTER TABLE "plans" ADD CONSTRAINT "plans_cycle_report_id_reports_id_fk" FOREIGN KEY ("cycle_report_id") REFERENCES "public"."reports"("id") ON DELETE set null ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "plans" ADD CONSTRAINT "plans_cycle_report_key" UNIQUE("cycle_report_id");