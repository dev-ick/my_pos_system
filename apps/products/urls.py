from django.urls import path

from .views import (
    ProductAdditionRequestView,
    ProductCatalogSyncView,
    ProductImageUploadSignatureView,
)

urlpatterns = [
    path("products/sync/", ProductCatalogSyncView.as_view(), name="product-sync"),
    path(
        "products/images/upload-signature/",
        ProductImageUploadSignatureView.as_view(),
        name="product-image-upload-signature",
    ),
    path(
        "products/requests/",
        ProductAdditionRequestView.as_view(),
        name="product-addition-requests",
    ),
    path(
        "products/requests/<int:request_id>/",
        ProductAdditionRequestView.as_view(),
        name="product-addition-request-review",
    ),
]