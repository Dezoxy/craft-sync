workspace "Library example" {
    model {
        reader = person "Reader"
        catalogue = softwareSystem "Catalogue" "Lists available titles."
        reader -> catalogue "Searches for a title"
    }
    views {
        systemContext catalogue "SystemContext" {
            include *
            autoLayout lr
        }
    }
}
