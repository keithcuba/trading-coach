CREATE TABLE "orders" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"trader_id" uuid NOT NULL,
	"upload_id" uuid NOT NULL,
	"account_id" uuid NOT NULL,
	"payload_enc" "bytea" NOT NULL
);
--> statement-breakpoint
ALTER TABLE "orders" ADD CONSTRAINT "orders_trader_id_traders_id_fk" FOREIGN KEY ("trader_id") REFERENCES "public"."traders"("id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "orders" ADD CONSTRAINT "orders_upload_trader_fk" FOREIGN KEY ("upload_id","trader_id") REFERENCES "public"."uploads"("id","trader_id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "orders" ADD CONSTRAINT "orders_account_trader_fk" FOREIGN KEY ("account_id","trader_id") REFERENCES "public"."accounts"("id","trader_id") ON DELETE cascade ON UPDATE no action;--> statement-breakpoint
CREATE INDEX "orders_upload_idx" ON "orders" USING btree ("upload_id");--> statement-breakpoint
CREATE INDEX "orders_trader_idx" ON "orders" USING btree ("trader_id");